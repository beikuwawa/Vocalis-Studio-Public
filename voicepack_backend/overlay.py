"""Audited source overlay: no changes are made in the external GSV directory."""

import ast
import shutil
from pathlib import Path

from .storage import file_hash, object_hash, read_json, write_json
from .runtime_diagnostics import timed, span, count


@timed("overlay.verify_source")
def verify_source(gsv_root, *, local_source=None):
    if local_source is not None:
        from .local_gsv import verified_local_source
        return verified_local_source(local_source)
    from .bundles import source_bundle, V5_BUNDLE, V5_COMMIT, CPUFAST_BUNDLE, CPUFAST_COMMIT
    bundle = source_bundle(gsv_root)
    from .source_baselines import verify_baseline
    if bundle.bundle_id == CPUFAST_BUNDLE:
        # 纯推理源码包：210 文件逐 SHA（含 637MB g2pw.pth）全部按冻结基线核对，
        # 没有裁剪组件、训练入口或可改写补丁位置。
        baseline, fingerprint, _ = verify_baseline(gsv_root, bundle.baseline_path)
        if baseline.get("commit") != CPUFAST_COMMIT:
            raise ValueError("CPUFast源码基线与已审计的上游commit不同，已阻止执行")
        return baseline, fingerprint
    baseline, fingerprint, _ = verify_baseline(gsv_root,
        bundle.baseline_path if bundle.bundle_id == V5_BUNDLE else None)
    if bundle.bundle_id == V5_BUNDLE and baseline.get("commit") != V5_COMMIT:
        raise ValueError("V5源码基线与冻结官方commit不同，已阻止执行")
    return baseline, fingerprint


def _replace_exact(source, old, new, relative, minimum=1):
    count = source.count(old)
    if count < minimum:
        raise ValueError("%s 的适配位置发生变化，已阻止执行" % relative)
    return source.replace(old, new)


def _training_guards(relative, source, strict):
    imports = ("from voicepack_backend.training_evidence import (EpochEvidence, assert_finite_gradients, "
               "assert_finite_parameters, optimizer_marker, assert_start_epoch, reject_resume_fallback, "
               "record_device_evidence)\n")
    if relative in ("GPT_SoVITS/s2_train.py", "GPT_SoVITS/s2_train_v3_lora.py"):
        # Small old unit-test snippets exercise the independent save condition.
        # Production make_overlay always requires the complete audited source.
        if "def train_and_evaluate(" not in source:
            if strict:
                raise ValueError("%s 缺少完整训练函数，已阻止执行" % relative)
            return source
        source = imports + source
        source = _replace_exact(source, "SummaryWriter(log_dir=hps.s2_ckpt_dir)",
                                "SummaryWriter(log_dir=hps.s2_ckpt_dir, flush_secs=2)", relative)
        # Keep the upstream image/diagnostic cadence; only the inexpensive totals need finer sampling.
        totals = '                writer.add_scalar("loss/g/total", loss_gen_all.detach(), global_step)\n'
        if relative.endswith("s2_train.py"):
            totals += '                writer.add_scalar("loss/d/total", loss_disc_all.detach(), global_step)\n'
        source = _replace_exact(source, "        global_step += 1",
                                "        if rank == 0 and (batch_idx == 0 or global_step % 5 == 0 or "
                                "global_step % hps.train.log_interval == 0):\n"
                                '            writer.add_scalar("vocalis/epoch", epoch, global_step)\n'
                                "            if global_step % hps.train.log_interval != 0:\n" + totals +
                                "        global_step += 1", relative)
        source = _replace_exact(source, "    except:  # 如果首次不能加载，加载pretrain\n",
                                "    except:  # 如果首次不能加载，加载pretrain\n        reject_resume_fallback()\n", relative)
        source = _replace_exact(source, '    print("start training from epoch %s" % epoch_str)',
                                '    assert_start_epoch(epoch_str)\n    print("start training from epoch %s" % epoch_str)', relative)
        source = _replace_exact(source, "    train_loader.batch_sampler.set_epoch(epoch)",
                                '    voicewt_epoch = EpochEvidence("sovits_train", epoch, rank, required_updates=%r)\n' %
                                (("g",) if relative.endswith("s2_train_v3_lora.py") else ("g", "d"),) +
                                "    train_loader.batch_sampler.set_epoch(epoch)", relative)
        core_inputs = "(ssl, spec, mel, text)" if relative.endswith("s2_train_v3_lora.py") else "(ssl, spec, y, text)"
        source = _replace_exact(source, "        with autocast(enabled=hps.train.fp16_run):",
                                '        record_device_evidence("sovits_train", net_g, ' + core_inputs + ')\n'
                                "        with autocast(enabled=hps.train.fp16_run):", relative)
        for suffix in ("g", "d"):
            if suffix == "d" and relative.endswith("s2_train_v3_lora.py"):
                continue
            loss = "loss_gen_all" if suffix == "g" else "loss_disc_all"
            source = _replace_exact(source, "        scaler.scale(%s).backward()" % loss,
                                    '        voicewt_epoch.loss(%s, "%s")\n        scaler.scale(%s).backward()' % (loss, suffix, loss), relative)
            source = _replace_exact(source, "        scaler.unscale_(optim_%s)" % suffix,
                                    '        scaler.unscale_(optim_%s)\n'
                                    '        voicewt_gradient_%s = assert_finite_gradients(net_%s.parameters(), "%s", scaler, optim_%s)' %
                                    (suffix, suffix, suffix, suffix, suffix), relative)
            source = _replace_exact(source, "        scaler.step(optim_%s)" % suffix,
                                    '        voicewt_before = optimizer_marker(optim_%s)\n'
                                    '        scaler.step(optim_%s)\n'
                                    '        assert_finite_parameters(net_%s.parameters(), "%s")\n'
                                    '        voicewt_epoch.update(optim_%s, voicewt_before, "%s", voicewt_gradient_%s)' %
                                    (suffix, suffix, suffix, suffix, suffix, suffix, suffix), relative)
        source = _replace_exact(source, "    if (epoch % hps.train.save_every_epoch == 0 or epoch == hps.train.epochs) and rank == 0:",
                                "    voicewt_epoch.finish(global_step)\n"
                                "    if (epoch % hps.train.save_every_epoch == 0 or epoch == hps.train.epochs) and rank == 0:", relative)
    elif relative == "GPT_SoVITS/AR/models/t2s_lightning_module.py":
        source = imports + source
        source = _replace_exact(source, "    def training_step(self, batch: Dict, batch_idx: int):",
                                "    def on_train_epoch_start(self):\n"
                                "        if not hasattr(self, '_voicewt_started'):\n"
                                "            assert_start_epoch(int(self.current_epoch) + 1)\n"
                                "            self._voicewt_started = True\n"
                                "        self._voicewt_epoch = EpochEvidence('gpt_train', int(self.current_epoch) + 1, int(self.global_rank))\n\n"
                                "    def on_train_epoch_end(self):\n"
                                "        self._voicewt_epoch.finish(int(self.global_step))\n\n"
                                "    def on_before_optimizer_step(self, optimizer):\n"
                                "        # Lightning calls this after scaler.unscale_, before its official scaler.step.\n"
                                "        scaler = getattr(self.trainer.precision_plugin, 'scaler', None)\n"
                                "        self._voicewt_gradient = assert_finite_gradients(self.model.parameters(), 'gpt', scaler, optimizer)\n\n"
                                "    def training_step(self, batch: Dict, batch_idx: int):", relative)
        source = _replace_exact(source, "    def training_step(self, batch: Dict, batch_idx: int):\n",
                                "    def training_step(self, batch: Dict, batch_idx: int):\n"
                                "        record_device_evidence('gpt_train', self.model, batch)\n", relative)
        source = _replace_exact(source, "        self.manual_backward(loss)",
                                '        self._voicewt_epoch.loss(loss, "gpt")\n        self.manual_backward(loss)', relative)
        source = _replace_exact(source, "            opt.step()",
                                '            self._voicewt_gradient = None\n'
                                '            voicewt_before = optimizer_marker(opt)\n'
                                '            opt.step()\n'
                                '            if self._voicewt_gradient is None:\n'
                                '                raise RuntimeError("Lightning did not expose unscaled gradient evidence")\n'
                                '            assert_finite_parameters(self.model.parameters(), "gpt")\n'
                                '            self._voicewt_epoch.update(getattr(opt, "optimizer", opt), voicewt_before, "gpt", self._voicewt_gradient)', relative)
    elif relative == "GPT_SoVITS/s1_train.py" and "    trainer.fit(model, data_module, ckpt_path=ckpt_path)" in source:
        source = imports + source
        source = _replace_exact(source, "TensorBoardLogger(name=output_dir.stem, save_dir=output_dir)",
                                "TensorBoardLogger(name=output_dir.stem, save_dir=output_dir, flush_secs=2)", relative)
        source = _replace_exact(source, "        logger=logger,",
                                "        logger=logger,\n        log_every_n_steps=1,", relative)
        source = _replace_exact(source, '    print("ckpt_path:", ckpt_path)',
                                '    if ckpt_path is None:\n        reject_resume_fallback()\n'
                                '    print("ckpt_path:", ckpt_path)', relative)
    elif strict and relative == "GPT_SoVITS/s1_train.py":
        raise ValueError("GPT入口缺少完整训练函数，已阻止执行")
    return source


def _inference_export_policy(relative, source):
    if relative in ("GPT_SoVITS/s2_train.py", "GPT_SoVITS/s2_train_v3_lora.py"):
        if "def train_and_evaluate(" not in source:
            return source
        old = "if rank == 0 and (hps.train.if_save_every_weights == True or epoch == hps.train.epochs):"
        new = ("if rank == 0 and should_save_inference(epoch, hps.train.epochs, "
               "legacy=(epoch % hps.train.save_every_epoch == 0 or epoch == hps.train.epochs) "
               "and (hps.train.if_save_every_weights == True or epoch == hps.train.epochs)):")
        call, replacement = "savee(", "save_sovits_candidate(savee, "
    elif relative == "GPT_SoVITS/s1_train.py" and "class my_model_ckpt(" in source:
        old = "if self.if_save_every_weights == True or trainer.current_epoch + 1 == self.config['train']['epochs']:"
        new = ("if should_save_inference(trainer.current_epoch + 1, self.config['train']['epochs'], "
               "legacy=self._every_n_epochs >= 1 and ((trainer.current_epoch + 1) % self._every_n_epochs == 0 "
               "or trainer.current_epoch + 1 == self.config['train']['epochs']) and "
               "(self.if_save_every_weights == True or trainer.current_epoch + 1 == self.config['train']['epochs'])):")
        call = "my_save("
        replacement = "save_gpt_candidate(my_save, trainer.current_epoch + 1, trainer.global_step, "
    else:
        return source
    lines = source.splitlines(keepends=True)
    blocks = [node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.If)
              and lines[node.lineno - 1].strip() == old]
    if len(blocks) != 1:
        raise ValueError("%s 的推理权重保存位置发生变化，已阻止执行" % relative)
    block = blocks[0]
    # Checkpoint cadence is unchanged; inference export has its own epoch selection.
    original = "".join(lines[block.lineno - 1:block.end_lineno])
    moved = "\n".join(line[4:] if line.startswith("    ") else line for line in original.split("\n"))
    moved = moved.replace(old, new, 1).replace(call, replacement)
    lines[block.lineno - 1:block.end_lineno] = [moved]
    imports = ("from voicepack_backend.training_weights import (should_save_inference, "
               "save_sovits_candidate, save_gpt_candidate)\n")
    return imports + "".join(lines)


def _device_source(relative, source, strict=False):
    """Only private entrypoints change; the physical mask belongs to the parent."""
    entries = ("GPT_SoVITS/s2_train.py", "GPT_SoVITS/s2_train_v3_lora.py", "GPT_SoVITS/s1_train.py")
    preparation = relative.startswith("GPT_SoVITS/prepare_datasets/") and relative.endswith(".py")
    if relative not in entries and not preparation:
        return source
    source = source.replace('if "_CUDA_VISIBLE_DEVICES" in os.environ:',
                            'if "_CUDA_VISIBLE_DEVICES" in os.environ and not os.environ.get("VOICEWT_DEVICE_INFO"):')
    statement = 'os.environ["CUDA_VISIBLE_DEVICES"] = hps.train.gpu_numbers.replace("-", ",")'
    source = source.replace(statement,
                            'if not os.environ.get("VOICEWT_DEVICE_INFO"):\n    ' + statement)
    if "import torch\n" not in source:
        if strict:
            raise ValueError("%s缺少完整设备初始化适配位置" % relative)
        return source
    source = source.replace("import torch\n", "import torch\n"
                            "from voicepack_backend.training_evidence import assert_execution_device, record_device_evidence\n"
                            "assert_execution_device(torch)\n", 1)
    if not preparation:
        return source
    mappings = {
        "1-get-text.py": ('            res = bert_model(**inputs, output_hidden_states=True)',
                          '            record_device_evidence("1a.bert", bert_model, inputs)\n'
                          '            res = bert_model(**inputs, output_hidden_states=True)'),
        "2-get-hubert-wav32k.py": ('    ssl = model.model(tensor_wav16.unsqueeze(0))',
                                  '    record_device_evidence("1b.hubert", model, tensor_wav16)\n'
                                  '    ssl = model.model(tensor_wav16.unsqueeze(0))'),
        "2-get-sv.py": ('    emb=sv.compute_embedding3(wav32k).cpu()',
                        '    record_device_evidence("1b.speaker", sv.embedding_model, wav32k)\n'
                        '    emb=sv.compute_embedding3(wav32k).cpu()'),
        "3-get-semantic.py": ('        codes = vq_model.extract_latent(ssl_content)',
                              '        record_device_evidence("1c.semantic", vq_model, ssl_content)\n'
                              '        codes = vq_model.extract_latent(ssl_content)'),
    }
    name = relative.rsplit("/", 1)[-1]
    if name in mappings:
        old, new = mappings[name]
        if name == "2-get-sv.py" and old not in source:
            old = '    emb = sv.compute_embedding3(wav32k).cpu()'
            new = '    record_device_evidence("1b.speaker", sv.embedding_model, wav32k)\n' + old
        if old in source:
            source = _replace_exact(source, old, new, relative)
        elif strict:
            raise ValueError("%s缺少实际模型/输入设备验证适配位置" % relative)
    return source


def local_g2pw_interface(source):
    if "        uncompress_path = download_and_decompress(model_dir)" in source:
        return "original"
    if "        self.model_dir = download_and_decompress(model_dir)" in source:
        return "archive"
    raise ValueError("本地 G2PW 入口缺少可禁用下载的适配位置：GPT_SoVITS/text/g2pw/onnx_api.py")


def patched_source(relative, source, gsv_root, strict_training=False, source_fingerprint=None,
                   cpu_fast=False, local_source=None, task_kind=None):
    """Small guarded transformations; run the original algorithms unchanged.

    ``cpu_fast``: CPUFast 源码包在运行期会**按 __file__／model_dir 位置重写**派生
    缓存（G2PW 静态资源缓存、phrase_overrides、jieba 词典缓存），因此它同样走
    overlay 私有副本，只在两处显式改锚：
    1. `chinese2.py` 的 `model_dir` 保持相对路径（相对 CWD=overlay），让静态资源
       缓存与 G2PW 数据字典都落在 overlay 里；
    2. `g2pw/torch_api.py` 的权重候选列表前置源码包内 608MB `g2pw.pth` 绝对路径，
       避免把大权重复制进每个任务目录。
    """
    source = _device_source(relative, source, strict_training)
    if relative == "tools/my_utils.py" and (local_source is not None or (Path(gsv_root) / "gsv_profile.json").is_file()):
        # This retained decoder only uses Gradio for warning messages. Match
        # the existing V5 non-WebUI shim; do not change audio calculations.
        source = _replace_exact(source, "import gradio as gr",
            'import warnings\n'
            'class _VoicewtWarnings:\n'
            '    @staticmethod\n'
            '    def Warning(message):\n'
            '        warnings.warn(str(message), RuntimeWarning)\n'
            'gr = _VoicewtWarnings()', relative)
        # Use the same audited decoder command as the V5 overlay. PATH in the
        # single runtime is deliberately restricted; neither decoding nor
        # warning adaptation changes the original audio calculations.
        source = _replace_exact(source, 'cmd=["ffmpeg", "-nostdin"]',
            'cmd=[os.environ["VOICEWT_FFMPEG"], "-nostdin"]', relative, minimum=2)
    if relative in ("GPT_SoVITS/s2_train.py", "GPT_SoVITS/s2_train_v3_lora.py", "GPT_SoVITS/s1_train.py"):
        address = 'os.environ["MASTER_ADDR"] = "localhost"'
        if strict_training or address in source:
            # These entrypoints train on one local Windows host. Avoid name
            # resolution choosing an unavailable IPv6 address for rendezvous.
            source = _replace_exact(source, address,
                                    'os.environ["MASTER_ADDR"] = "127.0.0.1"', relative)
    if relative == "GPT_SoVITS/text/g2pw/torch_api.py" and cpu_fast:
        absolute = str(Path(gsv_root) / "GPT_SoVITS/text/G2PWModel/g2pw.pth")
        source = _replace_exact(source,
                                "            pth_path = _find_first_existing_file(\n"
                                '                os.path.join(self.model_dir, "g2pw.pth"),\n',
                                "            pth_path = _find_first_existing_file(\n"
                                "                " + repr(absolute) + ",\n"
                                '                os.path.join(self.model_dir, "g2pw.pth"),\n',
                                relative)
    if relative == "GPT_SoVITS/text/chinese2.py" and not cpu_fast:
        absolute = str(Path(local_source["shared"] if local_source else gsv_root) / "GPT_SoVITS/text/G2PWModel")
        source = _replace_exact(source, 'model_dir="GPT_SoVITS/text/G2PWModel"',
                                "model_dir=" + repr(absolute), relative)
    if relative == "GPT_SoVITS/text/g2pw/onnx_api.py":
        from .source_baselines import legacy_baselines, g2pw_profile
        if source_fingerprint is None:
            # Direct adapter tests still bind the complete decoded file to an
            # approved per-file hash; unknown snippets are never auto-adapted.
            path = Path(gsv_root) / relative
            digest = file_hash(path) if path.is_file() else None
            identities = [fingerprint for _, doc, fingerprint in legacy_baselines()
                          if doc["files"].get(relative) == digest]
            if len(identities) != 1 or source != path.read_text(encoding="utf-8-sig"):
                raise ValueError("未知G2PW源码身份，已阻止适配")
            source_fingerprint = identities[0]
        profile = local_g2pw_interface(source) if local_source is not None else g2pw_profile(source_fingerprint)
        if profile == "original":
            old = "        uncompress_path = download_and_decompress(model_dir)"
            new = ('        uncompress_path = model_dir\n        if not os.path.isdir(model_dir):\n'
                   '            raise FileNotFoundError("G2PW model must be installed locally: " + model_dir)')
        else:
            old = "        self.model_dir = download_and_decompress(model_dir)"
            new = ('        self.model_dir = model_dir\n        if not os.path.isdir(self.model_dir):\n'
                   '            raise FileNotFoundError("G2PW model must be installed locally: " + self.model_dir)')
        if source.count(old) != 1:
            raise ValueError("%s 的适配位置发生变化，已阻止执行" % relative)
        source = source.replace(old, new)
    if relative in ("GPT_SoVITS/s2_train.py", "GPT_SoVITS/s2_train_v3_lora.py"):
        source = _replace_exact(source, "utils.get_logger(hps.data.exp_dir)",
                                "utils.get_logger(hps.s2_ckpt_dir)", relative)
        if relative.endswith("s2_train.py"):
            source = _replace_exact(source, '"%s/logs_s2_%s" % (hps.data.exp_dir, hps.model.version)',
                                    "hps.s2_ckpt_dir", relative)
        else:
            source = _replace_exact(source, '"%s/logs_s2_%s_lora_%s" % (hps.data.exp_dir, hps.model.version, hps.train.lora_rank)',
                                    "hps.s2_ckpt_dir", relative)
        source = _replace_exact(source, "if epoch % hps.train.save_every_epoch == 0 and rank == 0:",
                                "if (epoch % hps.train.save_every_epoch == 0 or epoch == hps.train.epochs) and rank == 0:", relative)
        source = _replace_exact(source, "if rank == 0 and hps.train.if_save_every_weights == True:",
                                "if rank == 0 and (hps.train.if_save_every_weights == True or epoch == hps.train.epochs):", relative)
    if relative == "GPT_SoVITS/s1_train.py":
        source = _replace_exact(source,
                                "if self._every_n_epochs >= 1 and (trainer.current_epoch + 1) % self._every_n_epochs == 0:",
                                "if self._every_n_epochs >= 1 and ((trainer.current_epoch + 1) % self._every_n_epochs == 0 "
                                "or trainer.current_epoch + 1 == self.config['train']['epochs']):", relative)
        source = _replace_exact(source, "if self.if_save_every_weights == True:",
                                "if self.if_save_every_weights == True or trainer.current_epoch + 1 == self.config['train']['epochs']:", relative)
    if cpu_fast or (local_source is not None and task_kind not in ("gpt_train", "sovits_train")):
        return source
    return _inference_export_policy(relative, _training_guards(relative, source, strict_training))


# CPUFast 运行期会在源码树内**重写**派生缓存（位置一变就重建）：G2PW 静态资源
# pickle、phrase_overrides_bundle、jieba 词性缓存，以及 TTS_Config 的私有 yaml。
# 因此 CPUFast 也必须走 overlay 私有副本。overlay 只跳过三件大载荷：两件 G2PW 权重
# 由 Anchored 补丁指向源码包，lid.176.bin 由 LangSegmenter 的 cache_dir 补丁指向
# 工作区；其余 59MB 全量复制（copy2 保 mtime，使上游缓存校验直接命中、不重建）。
CPUFAST_OVERLAY_SKIP = ("GPT_SoVITS/text/G2PWModel/g2pw.pth",
                        "GPT_SoVITS/text/G2PWModel/g2pW.onnx",
                        "GPT_SoVITS/pretrained_models/fast_langdetect/lid.176.bin")


def _core_vq_dependencies(source):
    imports = set()
    for node in ast.walk(ast.parse(source, filename="GPT_SoVITS/module/core_vq.py")):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level <= 1:
            if node.level:
                module = "module." + node.module if node.module else "module"
            else:
                module = node.module
            if module == "module":
                imports.update("module." + alias.name for alias in node.names)
            else:
                imports.add(module)
    return ["GPT_SoVITS/module/" + name + ".py" for name in ("distrib", "ddp_utils")
            if "module." + name in imports]


@timed("overlay.make_overlay")
def make_overlay(gsv_root, task_dir, *, verified_source=None, local_source=None, request=None):
    baseline, patch_fingerprint = (verified_source if verified_source is not None else
                                   verify_source(gsv_root, local_source=local_source))
    from .bundles import source_bundle, V5_BUNDLE, CPUFAST_BUNDLE
    if local_source is None:
        bundle = source_bundle(gsv_root)
    else:
        from .bundles import local_bundle
        version = "v5turbo" if local_source["family"] == "v5" else None
        selected = CPUFAST_BUNDLE if local_source["family"] == "cpufast" else None
        bundle = local_bundle(local_source, version, selected)
    fingerprint = local_source["source_fingerprint"] if local_source else patch_fingerprint
    from .storage import contained_path
    source_root, overlay = Path(gsv_root).resolve(), contained_path(task_dir, Path(task_dir) / "source_overlay")
    cpu_fast = bundle.bundle_id == CPUFAST_BUNDLE
    task_kind = (request or {}).get("kind")
    training_entries = ("GPT_SoVITS/s1_train.py", "GPT_SoVITS/s2_train.py", "GPT_SoVITS/s2_train_v3_lora.py")
    required = set()
    if local_source is not None and task_kind:
        version = request["gsv_version"]
        if task_kind == "inference":
            required.add("GPT_SoVITS/TTS_infer_pack/TTS.py")
        elif task_kind in ("gpt_train", "sovits_train"):
            from .configuration import training_entry
            required.add(training_entry(version, task_kind))
        else:
            stages = {"dataset_1a": "1-get-text.py", "dataset_1b": "2-get-hubert-wav32k.py",
                      "dataset_1c": "3-get-semantic.py"}
            scripts = stages.values() if task_kind == "dataset_all" else (stages[task_kind],)
            required.update("GPT_SoVITS/prepare_datasets/" + script for script in scripts)
            if "Pro" in version and task_kind in ("dataset_all", "dataset_1b"):
                required.add("GPT_SoVITS/prepare_datasets/2-get-sv.py")
    files = list(baseline["files"])
    core_vq_dependencies = ()
    for relative in files:
        if relative == "webui.py":
            continue  # Deliberately not copied or imported.
        if cpu_fast and relative in CPUFAST_OVERLAY_SKIP:
            count("overlay.skipped_large_payloads", 1)
            continue
        original = source_root / relative
        if local_source is not None:
            if task_kind and (relative in training_entries or relative.startswith("GPT_SoVITS/prepare_datasets/")):
                if relative not in required:
                    continue
            original = contained_path(source_root, original)
            if not original.is_file():
                if relative in core_vq_dependencies:
                    raise FileNotFoundError("本地 GSV 的 core_vq.py 引用的源码文件缺失：" + str(original))
                if relative in required:
                    raise FileNotFoundError("当前任务缺少本地 GSV 入口：" + str(original))
                continue
        count("overlay.files", 1)
        destination = contained_path(task_dir, overlay / relative)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if original.suffix.lower() == ".py":
            with span("overlay.read_source"):
                text = original.read_text(encoding="utf-8-sig")
            if (relative == "GPT_SoVITS/module/core_vq.py" and local_source is not None
                    and local_source["adapter"] in ("legacy-original", "legacy-archive")):
                core_vq_dependencies = _core_vq_dependencies(text)
                files.extend(path for path in core_vq_dependencies if path not in baseline["files"])
            with span("overlay.transform_source"):
                if bundle.bundle_id == V5_BUNDLE or (local_source and local_source["adapter"] == "v5-a3035089"):
                    from .v5_overlay import patched_source_v5
                    text = patched_source_v5(relative, text, bundle, task_kind=task_kind)
                else:
                    text = patched_source(relative, text, source_root, strict_training=True,
                                          source_fingerprint=patch_fingerprint, cpu_fast=cpu_fast,
                                          local_source=local_source, task_kind=task_kind)
            with span("overlay.write_source"):
                destination.write_text(text, encoding="utf-8")
        else:
            with span("overlay.copy_resource"):
                if cpu_fast:
                    # 保 mtime：上游把源码文件 mtime 写进派生缓存签名，改时间戳会
                    # 触发整棵前端缓存重建（慢且无意义）。
                    shutil.copy2(str(original), str(destination))
                else:
                    shutil.copyfile(str(original), str(destination))
    write_json(overlay / "source_manifest.json", {"source_fingerprint": fingerprint,
                                                  "bundle": baseline["bundle"], "backend_bundle_id": bundle.bundle_id,
                                                  "transform_version": 7})
    return overlay, fingerprint
