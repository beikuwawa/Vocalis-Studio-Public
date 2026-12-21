"""Launch one selected GSV script with the task's interpreter and private cwd."""

import argparse
import json
import os
import runpy
import sys
from pathlib import Path


def _limit_training_loader(loader):
    """Avoid serial Windows imports per loader worker; retain asynchronous prefetch."""
    from functools import wraps

    original = loader.__init__

    @wraps(original)
    def initialize(self, *args, **kwargs):
        if kwargs.get("num_workers", 0) > 1:
            kwargs["num_workers"] = 1
        original(self, *args, **kwargs)

    loader.__init__ = initialize


def guard_native_training_children(root, *, single_gpu_training=False):
    """Windows spawns a new interpreter for each native training/data-loader process."""
    from voicepack_backend.native_gsv_io import protect_gsv_root
    protect_gsv_root(root)
    if os.name != "nt":
        return
    root = Path(root)
    scratch = Path.cwd()
    if root.drive.casefold() != scratch.drive.casefold():
        # This import uses relpath(__file__), including in spawned training
        # processes. Resolve its actual locale directory before restoring cwd.
        previous_path = sys.path[:]
        try:
            sys.path[:0] = [str(root), str(root / "GPT_SoVITS")]
            os.chdir(root)
            from tools.i18n import i18n
            if hasattr(i18n, "I18N_JSON_DIR"):
                i18n.I18N_JSON_DIR = str(Path(i18n.I18N_JSON_DIR).resolve())
        finally:
            sys.path[:] = previous_path
            os.chdir(scratch)
    if os.environ.get("MASTER_ADDR") == "localhost":
        os.environ["MASTER_ADDR"] = "127.0.0.1"
    from multiprocessing import spawn
    if single_gpu_training:
        # S1 creates the loader here. S2 creates it in a spawned GPU rank.
        from torch.utils.data import DataLoader
        _limit_training_loader(DataLoader)
    if spawn.is_forking(sys.argv) and os.environ.get("VOICEWT_TRAINING_TASK_ID"):
        # A training parent may wait indefinitely for a loader/rank which failed
        # before joining its rendezvous. Relay its exit over the task's stderr.
        start = spawn.spawn_main

        def checked_start(*args, **kwargs):
            try:
                start(*args, **kwargs)
            except BaseException as exc:
                code = exc.code if isinstance(exc, SystemExit) else 1
                if code not in (None, 0):
                    code = int(code) if isinstance(code, int) else 1
                    print(f"VOICEWT_TRAIN_CHILD_FAILED {os.getpid()} {code}", file=sys.stderr, flush=True)
                raise

        spawn.spawn_main = checked_start
    original = spawn.get_command_line
    # Windows Python 3.9 wraps -c in double quotes. repr(path) can itself
    # contain double quotes for an apostrophe, breaking the child command.
    os.environ["VOICEWT_SPAWN_APP"] = str(Path(__file__).resolve().parent.parent)
    os.environ["VOICEWT_TASK_GSV_ROOT"] = str(root)
    prefix = ("import os, sys; sys.path.insert(0, os.environ['VOICEWT_SPAWN_APP']); "
              "from voicepack_backend.launcher import guard_native_training_children; "
              "guard_native_training_children(os.environ['VOICEWT_TASK_GSV_ROOT'], "
              "single_gpu_training=%r); " % single_gpu_training)

    def command_line(**kwargs):
        command = original(**kwargs)
        # Standard multiprocessing command under the selected GSV Python.
        index = command.index("-c") + 1
        command[index] = prefix + command[index]
        return command

    spawn.get_command_line = command_line


def use_local_training_rendezvous():
    # The Windows entrypoints unconditionally set MASTER_ADDR to localhost
    # inside main. Select IPv4 at the native Gloo rendezvous, after that write.
    import torch.distributed as dist
    from functools import wraps
    initialize = dist.init_process_group

    @wraps(initialize)
    def initialize_local(*args, **kwargs):
        if os.environ.get("MASTER_ADDR") == "localhost":
            os.environ["MASTER_ADDR"] = "127.0.0.1"
        return initialize(*args, **kwargs)

    dist.init_process_group = initialize_local


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    roots = parser.add_mutually_exclusive_group(required=True)
    roots.add_argument("--overlay")
    roots.add_argument("--gsv-root")
    parser.add_argument("--script", required=True)
    parser.add_argument("script_args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from voicepack_backend.portable_runtime import install_dll_directories, isolate_source_imports
    from voicepack_backend.language_resources import (language_environment, disable_open_jtalk_download,
                                                       verify_language_resources)
    local_source = json.loads(os.environ.get("VOICEWT_LOCAL_GSV_SOURCE", "null"))
    isolate_source_imports(local_source)
    install_dll_directories(os.environ["VOICEWT_TASK_GSV_ROOT"], local_source=local_source)
    os.environ.update(language_environment(os.environ["VOICEWT_TASK_GSV_ROOT"],
                                           os.environ.get("VOICEWT_TASK_SHARED_ROOT"), local_source=local_source))
    verify_language_resources(os.environ["VOICEWT_TASK_GSV_ROOT"], local_source=local_source)
    root = Path(args.gsv_root or args.overlay).resolve()
    if args.gsv_root:
        if not local_source or root != Path(local_source["root"]).resolve():
            raise ValueError("原生入口与本次任务绑定的 GSV 目录不一致")
        mask = os.environ.get("CUDA_VISIBLE_DEVICES", "")
        training = Path(args.script).name in ("s1_train.py", "s2_train.py", "s2_train_v3_lora.py")
        guard_native_training_children(root, single_gpu_training=bool(
            training and os.environ.get("VOICEWT_TRAINING_TASK_ID") and mask and "," not in mask))
        if os.name == "nt" and os.environ.get("VOICEWT_TRAINING_TASK_ID"):
            use_local_training_rendezvous()
    sys.path[:0] = [str(root / "GPT_SoVITS"), str(root), str(root / "GPT_SoVITS/eres2net")]
    # G2p_en may attempt an NLTK download during import. This integration does
    # not install missing models or dictionaries implicitly.
    import nltk
    def no_download(*unused, **kwargs):
        raise RuntimeError("缺少本地 NLTK 资源；禁止自动下载，请安装所需组件后重试")
    nltk.download = no_download
    # GSV text cleaner imports Japanese even for other project languages.
    # Prevent the installed SDK from fetching a dictionary into its package.
    import pyopenjtalk
    disable_open_jtalk_download(pyopenjtalk)
    script_args = args.script_args[1:] if args.script_args[:1] == ["--"] else args.script_args
    script = (root / args.script).resolve()
    script.relative_to(root)
    if not script.is_file():
        raise FileNotFoundError(str(script))
    sys.argv = [str(script)] + script_args
    runpy.run_path(str(script), run_name="__main__")


if __name__ == "__main__":
    main()
