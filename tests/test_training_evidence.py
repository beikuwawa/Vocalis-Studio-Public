"""Contract/numerical gate tests, without running the GSV trainer."""

import ast
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from voicepack_backend import verify_weights
from voicepack_backend.bundles import request_bundle
from voicepack_backend.overlay import patched_source
from voicepack_backend.training_evidence import (
    EpochEvidence, assert_finite_gradients, assert_finite_tree, assert_start_epoch,
    assert_finite_parameters, optimizer_marker, reject_resume_fallback, validate_epoch_evidence,
)


class NativeTrainingLoaderTests(unittest.TestCase):
    def test_windows_single_gpu_preserves_prefetch_and_leaves_zero_workers_alone(self):
        from voicepack_backend.launcher import _limit_training_loader

        class Loader:
            def __init__(self, dataset, **kwargs):
                self.dataset, self.options = dataset, kwargs

        _limit_training_loader(Loader)
        for count, prefetch in ((5, 3), (4, 16)):
            source = object()
            loader = Loader(source, num_workers=count, persistent_workers=True, prefetch_factor=prefetch)
            self.assertIs(loader.dataset, source)
            self.assertEqual(loader.options, dict(num_workers=1, persistent_workers=True, prefetch_factor=prefetch))
        self.assertEqual(Loader(None, num_workers=0).options, {"num_workers": 0})
        self.assertEqual(Loader(None).options, {})


class FakeTensor:
    def __init__(self, value):
        self.value = value

    def is_floating_point(self):
        return True

    def is_complex(self):
        return False

    def all(self):
        return self

    def item(self):
        return self.value

    def half(self):
        return self


def fake_torch():
    import math
    module = ModuleType("torch")
    module.is_tensor = lambda value: isinstance(value, FakeTensor)
    module.isfinite = lambda value: FakeTensor(math.isfinite(value.value))
    module.equal = lambda left, right: left.value == right.value
    return module


class FakeScaler:
    """Explicit synthetic scaler state, not a CUDA or AMP execution claim."""
    def __init__(self, found_inf=0, enabled=True, scale=65536., missing=False):
        self.found_inf, self.enabled, self.scale, self.missing = found_inf, enabled, scale, missing

    def is_enabled(self):
        return self.enabled

    def get_scale(self):
        return self.scale

    def _found_inf_per_device(self, optimizer):
        return {} if self.missing else {"cuda:0": FakeTensor(self.found_inf)}


class MeasuredEpochTests(unittest.TestCase):
    def test_nested_nonfinite_weights_and_gradient_are_rejected(self):
        with patch.dict(sys.modules, {"torch": fake_torch()}):
            for value in (float("nan"), float("inf"), FakeTensor(float("nan"))):
                with self.subTest(value=value), self.assertRaisesRegex(ValueError, "非有限"):
                    assert_finite_tree({"weight": [value]})
            assert_finite_tree({"weight": [FakeTensor(1.2), 4]})
            with self.assertRaisesRegex(ValueError, "非有限"):
                assert_finite_gradients([SimpleNamespace(grad=FakeTensor(float("inf")))], "g")
            with self.assertRaisesRegex(ValueError, "没有实际梯度"):
                assert_finite_gradients([SimpleNamespace(grad=None)], "g")

    def test_optimizer_updates_require_real_state_step_increase(self):
        optimizer = SimpleNamespace(state={1: {"step": FakeTensor(4)}})
        self.assertEqual(optimizer_marker(SimpleNamespace(optimizer=optimizer)), 4)
        measured = EpochEvidence("gpt_train", 1, 0)
        with self.assertRaisesRegex(ValueError, "未实际更新"):
            measured.update(optimizer, 4, "gpt")
        optimizer.state[1]["step"] = FakeTensor(5)
        measured.update(optimizer, 4, "gpt")
        self.assertEqual(measured.updates, {"gpt": 1})

    def test_epoch_journal_is_measured_and_all_epochs_and_ranks_required(self):
        request = {"task_id": "task", "kind": "sovits_train", "gsv_version": "v4"}
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {
            "VOICEWT_TRAINING_EVIDENCE_DIR": temporary, "VOICEWT_TRAINING_TASK_ID": "task",
        }), patch.dict(sys.modules, {"torch": fake_torch()}), redirect_stdout(io.StringIO()) as output:
            for epoch in (1, 2):
                measured = EpochEvidence("sovits_train", epoch, 0)
                measured.loss(1.0 / epoch, "g")
                optimizer = SimpleNamespace(state={1: {"step": epoch}})
                measured.update(optimizer, epoch - 1, "g")
                measured.finish(epoch)
            result = validate_epoch_evidence(request, temporary, 2)
            self.assertEqual(result["ranks"][0]["optimizer_updates"], {"g": 2})
            self.assertIn('VOICEWT_TRAIN_EPOCH ', output.getvalue())
            with self.assertRaisesRegex(ValueError, "指定末轮"):
                validate_epoch_evidence(request, temporary, 3)
            with self.assertRaisesRegex(ValueError, "rank 1"):
                validate_epoch_evidence(request, temporary, 2, num_devices=2)
            request["task_id"] = "another"
            with self.assertRaisesRegex(ValueError, "身份"):
                validate_epoch_evidence(request, temporary, 2)

    def test_resume_cannot_silently_fall_back_or_restart_from_wrong_epoch(self):
        with patch.dict(os.environ, {"VOICEWT_TRAINING_RESUME_REQUIRED": "1", "VOICEWT_TRAINING_START_EPOCH": "6"}):
            with self.assertRaisesRegex(RuntimeError, "恢复失败"):
                reject_resume_fallback()
            with self.assertRaisesRegex(ValueError, "起始轮次"):
                assert_start_epoch(1)
            assert_start_epoch(6)


class ExplicitAmpSkipTests(unittest.TestCase):
    def gradient(self, optimizer, found_inf=0, value=1., **kwargs):
        return assert_finite_gradients([SimpleNamespace(grad=FakeTensor(value))], "g",
                                      FakeScaler(found_inf, **kwargs), optimizer)

    def test_only_enabled_explicit_found_inf_can_allow_nonfinite_gradients(self):
        optimizer = SimpleNamespace(state={})
        with patch.dict(sys.modules, {"torch": fake_torch()}):
            accepted = self.gradient(optimizer, found_inf=1, value=float("inf"))
            self.assertFalse(accepted["finite"])
            self.assertEqual(accepted["nonfinite_count"], 1)
            self.assertTrue(accepted["amp"]["overflow"])
            for kwargs in ({"found_inf": 0}, {"found_inf": 1, "enabled": False},
                           {"found_inf": 1, "missing": True}):
                with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ValueError, "非有限"):
                    self.gradient(optimizer, value=float("inf"), **kwargs)
            with self.assertRaisesRegex(ValueError, "没有实际梯度"):
                assert_finite_gradients([SimpleNamespace(grad=None)], "g", FakeScaler(1), optimizer)

    def test_skipped_batch_is_not_an_update_or_a_complete_epoch(self):
        optimizer = SimpleNamespace(state={})
        with patch.dict(sys.modules, {"torch": fake_torch()}), redirect_stdout(io.StringIO()) as output:
            measured = EpochEvidence("sovits_train", 1, 0)
            measured.loss(1., "g")
            gradient = self.gradient(optimizer, found_inf=1, value=float("inf"))
            measured.update(optimizer, 0, "g", gradient)
            self.assertEqual(measured.updates, {})
            self.assertEqual(measured.amp_skipped_updates, {"g": 1})
            self.assertIn("amp_optimizer_skipped", output.getvalue())
            with self.assertRaisesRegex(ValueError, "实际优化器更新"):
                measured.finish(1)

    def test_later_finite_real_update_completes_epoch_with_explicit_skip_record(self):
        optimizer = SimpleNamespace(state={})
        request = {"task_id": "task", "kind": "sovits_train", "gsv_version": "v4"}
        with tempfile.TemporaryDirectory() as directory, patch.dict(sys.modules, {"torch": fake_torch()}), \
                patch.dict(os.environ, {"VOICEWT_TRAINING_EVIDENCE_DIR": directory,
                                        "VOICEWT_TRAINING_TASK_ID": "task"}), redirect_stdout(io.StringIO()):
            measured = EpochEvidence("sovits_train", 1, 0)
            measured.loss(1., "g")
            measured.update(optimizer, 0, "g", self.gradient(optimizer, 1, float("inf")))
            finite = self.gradient(optimizer, 0, 1.)
            optimizer.state[1] = {"step": 1}
            measured.update(optimizer, 0, "g", finite)
            record = measured.finish(2)
            self.assertEqual(record["updates"], {"g": 1})
            self.assertEqual(record["amp_skipped_updates"], {"g": 1})
            self.assertEqual(record["gradient_validation_scope"], "applied_optimizer_updates")
            validated = validate_epoch_evidence(request, directory, 1)
            self.assertEqual(validated["ranks"][0]["optimizer_updates"], {"g": 1})

    def test_all_gpt_amp_skips_explain_finite_loss_without_publishing_epoch(self):
        optimizer = SimpleNamespace(state={})
        with tempfile.TemporaryDirectory() as directory, patch.dict(sys.modules, {"torch": fake_torch()}), \
                patch.dict(os.environ, {"VOICEWT_TRAINING_EVIDENCE_DIR": directory,
                                        "VOICEWT_TRAINING_TASK_ID": "task"}), redirect_stdout(io.StringIO()):
            measured = EpochEvidence("gpt_train", 1, 0)
            measured.loss(3.2, "gpt")
            for _ in range(2):
                measured.update(optimizer, 0, "gpt", self.gradient(optimizer, 1, float("inf")))
            with self.assertRaisesRegex(ValueError, "有有限loss.*2次.*全部被AMP.*没有实际优化器更新.*新任务"):
                measured.finish(2)
            self.assertEqual(measured.updates, {})
            self.assertEqual(measured.amp_skipped_updates, {"gpt": 2})
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_non_lora_epoch_still_needs_both_optimizers_to_really_update(self):
        measured = EpochEvidence("sovits_train", 1, 0, required_updates=("g", "d"))
        with patch.dict(sys.modules, {"torch": fake_torch()}), redirect_stdout(io.StringIO()):
            measured.loss(1., "g")
            measured.loss(1., "d")
            generator = SimpleNamespace(state={1: {"step": 1}})
            discriminator = SimpleNamespace(state={})
            measured.update(generator, 0, "g")
            measured.update(discriminator, 0, "d", self.gradient(discriminator, 1, float("inf")))
            with self.assertRaisesRegex(ValueError, "实际优化器更新"):
                measured.finish(1)

    def test_false_skip_or_wrong_optimizer_evidence_is_rejected(self):
        optimizer = SimpleNamespace(state={})
        measured = EpochEvidence("sovits_train", 1, 0)
        with patch.dict(sys.modules, {"torch": fake_torch()}):
            overflow = self.gradient(optimizer, 1, float("inf"))
            optimizer.state[1] = {"step": 1}
            with self.assertRaisesRegex(ValueError, "不一致"):
                measured.update(optimizer, 0, "g", overflow)
            with self.assertRaisesRegex(ValueError, "不一致"):
                measured.update(SimpleNamespace(state={}), 0, "g", overflow)
            optimizer.state = {}
            with self.assertRaisesRegex(ValueError, "未实际更新"):
                measured.update(optimizer, 0, "g", self.gradient(optimizer, 0, 1.))

    def test_losses_weights_and_invalid_scaler_state_remain_fatal(self):
        with patch.dict(sys.modules, {"torch": fake_torch()}):
            with self.assertRaisesRegex(ValueError, "非有限"):
                EpochEvidence("sovits_train", 1, 0).loss(float("nan"), "g")
            parameter = SimpleNamespace(requires_grad=True, detach=lambda: FakeTensor(float("inf")))
            with self.assertRaisesRegex(ValueError, "非有限"):
                assert_finite_parameters([parameter], "g")
            with self.assertRaisesRegex(ValueError, "证据无效"):
                self.gradient(SimpleNamespace(state={}), found_inf=1, scale=float("nan"))


class FinalEpochGateTests(unittest.TestCase):
    def call_gate(self, kind="gpt_train", export_epoch=20, checkpoint_epoch=20, values_match=True):
        target = 20 if kind == "gpt_train" else 10
        record = {"path": "final-export", "epoch": export_epoch, "info": "GPT-e20" if kind == "gpt_train" else "10epoch_40iteration"}
        checkpoint = {"path": "final-checkpoint", "epoch": checkpoint_epoch, "global_step": 40,
                      "role": "g", "optimizer_steps": 40, "finite": True}
        request = {"task_id": "task", "kind": kind, "gsv_version": "v4", "parameters": {
            "gpt_epochs": target, "sovits_epochs": target}}
        evidence = {"ranks": [{"epochs": [{"global_step": 40}], "optimizer_updates": {"gpt" if kind == "gpt_train" else "g": 40}}]}
        specification = {"request": request, "config": {"train": {"epochs": target}},
                         "overlay": "unused", "evidence_dir": "unused", "exports": ["final-export"],
                         "checkpoints": ["final-checkpoint"]}
        torch = fake_torch()
        torch.load = lambda path, **kwargs: (
            {"weight": {"w": FakeTensor(1 if values_match else 2)}, "info": record["info"]}
            if path == "final-export" else {"state_dict": {"w": FakeTensor(1)}, "model": {"w": FakeTensor(1)}})
        ckpt = ModuleType("process_ckpt")
        ckpt.load_sovits_new = lambda path: torch.load(path)
        with patch.dict(sys.modules, {"torch": torch, "process_ckpt": ckpt}), \
                patch("voicepack_backend.training_evidence.validate_epoch_evidence", return_value=evidence), \
                patch.object(verify_weights, "verify", return_value=[record]), \
                patch.object(verify_weights, "verify_checkpoints", return_value=[checkpoint]):
            return verify_weights.verify_completion(specification)

    def test_gpt_twentieth_epoch_and_matching_export_are_required(self):
        result = self.call_gate()
        self.assertEqual(result["completed_epochs"], 20)
        self.assertEqual(result["final_export"], "final-export")
        for export, checkpoint in ((19, 20), (20, 19), (21, 20)):
            with self.subTest(export=export, checkpoint=checkpoint), self.assertRaises(ValueError):
                self.call_gate(export_epoch=export, checkpoint_epoch=checkpoint)
        with self.assertRaisesRegex(ValueError, "参数不一致"):
            self.call_gate(values_match=False)

    def test_sovits_tenth_epoch_and_global_step_are_required(self):
        self.assertEqual(self.call_gate("sovits_train", 10, 10)["target_epochs"], 10)
        with self.assertRaises(ValueError):
            self.call_gate("sovits_train", 9, 10)

    def test_export_info_is_not_filename_guess(self):
        self.assertEqual(verify_weights.export_epoch("gpt_train", "GPT-e20"), 20)
        self.assertEqual(verify_weights.export_epoch("sovits_train", "10epoch_44iteration"), 10)
        for info in ("gpt-e20", "GPT-e20 extra", "20", "1epoch_naniteration"):
            with self.subTest(info=info), self.assertRaises(ValueError):
                verify_weights.export_epoch("gpt_train", info)


class TrainingOverlayGuardTests(unittest.TestCase):
    def test_real_audited_training_sources_compile_with_numerical_and_resume_guards(self):
        for version, kind, relative in (
            ("v2ProPlus", "sovits_train", "GPT_SoVITS/s2_train.py"),
            ("v4", "sovits_train", "GPT_SoVITS/s2_train_v3_lora.py"),
            ("v4", "gpt_train", "GPT_SoVITS/s1_train.py"),
            ("v4", "gpt_train", "GPT_SoVITS/AR/models/t2s_lightning_module.py"),
        ):
            with self.subTest(relative=relative):
                gsv = request_bundle({"kind": kind, "gsv_version": version}).source_root
                path = gsv / relative
                before = path.read_bytes()
                # Match make_overlay's universal-newline read while retaining the original bytes.
                with io.TextIOWrapper(io.BytesIO(before), encoding="utf-8-sig") as source:
                    patched = patched_source(relative, source.read(), gsv, strict_training=True)
                ast.parse(patched)
                self.assertIn("voicepack_backend.training_evidence", patched)
                self.assertEqual(path.read_bytes(), before)
                if relative.endswith(("s2_train.py", "s2_train_v3_lora.py", "s1_train.py")):
                    self.assertIn('os.environ["MASTER_ADDR"] = "127.0.0.1"', patched)
                    self.assertNotIn('os.environ["MASTER_ADDR"] = "localhost"', patched)
                    self.assertIn("reject_resume_fallback()", patched)
                if relative.endswith(("s2_train.py", "s2_train_v3_lora.py", "t2s_lightning_module.py")):
                    self.assertIn("assert_finite_gradients", patched)
                    self.assertIn("optimizer_marker", patched)
                    self.assertIn("EpochEvidence", patched)
                if relative.endswith(("s2_train.py", "s2_train_v3_lora.py")):
                    self.assertIn('assert_finite_gradients(net_g.parameters(), "g", scaler, optim_g)', patched)
                    self.assertIn('voicewt_epoch.update(optim_g, voicewt_before, "g", voicewt_gradient_g)', patched)
                    # The official step and dynamic scale update stay present.
                    self.assertEqual(patched.count("        scaler.step(optim_g)"), 1)
                    self.assertEqual(patched.count("        scaler.update()"), 1)

    def test_lightning_gradient_hook_observes_unscaled_raw_optimizer_and_preserves_step(self):
        # Execute only the real patched step/hook with explicit test doubles.
        # This verifies adapter sequencing; it is not a Lightning/GPU execution.
        gsv = request_bundle({"kind": "gpt_train", "gsv_version": "v4"}).source_root
        relative = "GPT_SoVITS/AR/models/t2s_lightning_module.py"
        patched = patched_source(relative, (gsv / relative).read_text(encoding="utf-8-sig"),
                                 gsv, strict_training=True)
        tree = ast.parse(patched)
        cls = next(node for node in tree.body if isinstance(node, ast.ClassDef))
        methods = [node for node in cls.body if isinstance(node, ast.FunctionDef)
                   and node.name in ("training_step", "on_before_optimizer_step")]
        isolated = ast.Module(body=methods, type_ignores=[])
        namespace = {"Dict": dict, "EpochEvidence": EpochEvidence,
                     "assert_finite_gradients": assert_finite_gradients,
                     "assert_finite_parameters": assert_finite_parameters,
                     "optimizer_marker": optimizer_marker,
                     "record_device_evidence": lambda *args: None}
        exec(compile(isolated, "<patched-lightning-evidence>", "exec"), namespace)
        for overflow in (False, True):
            with self.subTest(overflow=overflow), patch.dict(sys.modules, {"torch": fake_torch()}), \
                    redirect_stdout(io.StringIO()):
                raw = SimpleNamespace(state={})
                parameter = SimpleNamespace(grad=FakeTensor(float("inf") if overflow else 1.),
                                            requires_grad=True, detach=lambda: FakeTensor(1.))
                scaler = FakeScaler(1 if overflow else 0, missing=True)
                events = []
                host = SimpleNamespace(top_k=3, model=SimpleNamespace(parameters=lambda: [parameter],
                    forward_old=lambda *args: (1., 1.)), config={"train": {}},
                    trainer=SimpleNamespace(precision_plugin=SimpleNamespace(scaler=scaler)),
                    manual_backward=lambda loss: events.append("backward"), log=lambda *args, **kwargs: None,
                    _voicewt_epoch=EpochEvidence("gpt_train", 1, 0))
                def official_wrapper_step():
                    events.append("official_unscale")
                    scaler.missing = False
                    namespace["on_before_optimizer_step"](host, raw)
                    events.append("official_step")
                    if not overflow:
                        raw.state[1] = {"step": 1}
                    events.append("official_scale_update")
                wrapper = SimpleNamespace(optimizer=raw, step=official_wrapper_step,
                                          zero_grad=lambda: events.append("zero"))
                host.optimizers = lambda: wrapper
                host.lr_schedulers = lambda: SimpleNamespace(step=lambda: events.append("scheduler"),
                                                              get_last_lr=lambda: [0.001])
                batch = {key: None for key in ("phoneme_ids", "phoneme_ids_len", "semantic_ids",
                                               "semantic_ids_len", "bert_feature")}
                namespace["training_step"](host, batch, 4)
                self.assertEqual(events, ["backward", "official_unscale", "official_step",
                                           "official_scale_update", "zero", "scheduler"])
                self.assertEqual(host._voicewt_gradient["amp"]["optimizer_id"], id(raw))
                self.assertEqual(host._voicewt_epoch.updates, {} if overflow else {"gpt": 1})
                self.assertEqual(host._voicewt_epoch.amp_skipped_updates, {"gpt": 1} if overflow else {})
        self.assertEqual(patched.count("            opt.step()"), 1)
        self.assertNotIn('assert_finite_gradients(self.model.parameters(), "gpt")', patched)

    def test_production_overlay_requires_full_training_source(self):
        with self.assertRaisesRegex(ValueError, "缺少完整"):
            patched_source("GPT_SoVITS/s2_train.py", "logger = utils.get_logger(hps.data.exp_dir)\n"
                           'os.environ["MASTER_ADDR"] = "localhost"\n'
                           'save_root = "%s/logs_s2_%s" % (hps.data.exp_dir, hps.model.version)\n'
                           "if epoch % hps.train.save_every_epoch == 0 and rank == 0:\n"
                           "    if rank == 0 and hps.train.if_save_every_weights == True:\n        pass\n",
                           Path("unused"), strict_training=True)


if __name__ == "__main__":
    unittest.main()
