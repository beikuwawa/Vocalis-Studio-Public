"""Local language tools for the audio desk. No model imports in the IPC service."""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path

from .application_paths import get_app_paths
from .storage import read_json, write_json
from .tool_paths import get_tool_paths
from .win_job import WindowsJob
from .translation_package import MODEL_NAME, install_translation, installed


LANGUAGES = {"zh": "Simplified Chinese", "en": "English", "ja": "natural Japanese in plain form (常体)"}


def component_state():
    bundled = installed()
    if bundled is not None:
        return bundled
    base = get_app_paths().data_dir
    record = base / "desk_translator.json"
    saved = read_json(record) if record.is_file() else {}
    folder = base / "tool" / "desk_translation"
    executable = Path(saved.get("executable") or folder / "llama-completion.exe")
    model = Path(saved.get("model") or folder / MODEL_NAME)
    return {"managed": False, "executable": str(executable), "model": str(model), "runtime_found": executable.is_file(),
            "model_found": model.is_file(), "ready": executable.is_file() and model.is_file()}


def configure_translation(field, raw):
    if field not in ("executable", "model") or not isinstance(raw, str):
        raise ValueError("请选择本地 llama.cpp 程序或 Qwen GGUF 模型。")
    path = Path(raw)
    if not path.is_absolute() or not path.is_file():
        raise ValueError("所选文件不存在。")
    if field == "executable":
        if path.name.casefold() != "llama-completion.exe":
            raise ValueError("请选择 llama.cpp Windows 解压目录中的 llama-completion.exe。")
    else:
        with path.open("rb") as stream:
            header = stream.read(24)
        if (path.suffix.casefold() != ".gguf" or len(header) != 24 or header[:4] != b"GGUF"
                or int.from_bytes(header[4:8], "little") not in (2, 3)
                or not int.from_bytes(header[8:16], "little")):
            raise ValueError("该文件没有受支持的 GGUF 模型头。")
    current = component_state()
    if current["managed"]:
        raise ValueError("已安装独立翻译组件，不能混用旧运行器或其他模型。")
    values = {key: current[key] for key in ("executable", "model")}
    values[field] = str(path.resolve())
    write_json(get_app_paths().data_dir / "desk_translator.json", values)
    return component_state()


def run_owned(command, cwd, env, cancelled, *, payload=None):
    if cancelled():
        raise RuntimeError("已取消。")
    with subprocess.Popen(command, stdin=subprocess.PIPE if payload is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd, env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as child:
        job = None
        try:
            if os.name == "nt":
                job = WindowsJob()
                job.assign(child.pid)
            pending = payload
            while not cancelled():
                try:
                    stdout, stderr = child.communicate(pending, timeout=.12)
                    if child.returncode:
                        detail = stderr.decode("utf-8", "replace").strip().splitlines()
                        raise ValueError((detail[-1] if detail else f"本地进程已退出（{child.returncode}）")[:1000])
                    return stdout.decode("utf-8", "strict").strip()
                except subprocess.TimeoutExpired:
                    pending = None
            raise RuntimeError("已取消。")
        finally:
            if job:
                job.close()
            if child.poll() is None:
                child.kill()
                child.wait()


def recognize_selection(flow, settings, material, selection, cancelled, *, report=None):
    from .asr_session import run_selection
    from .audio_desk import render_material

    if report:
        report("正在准备本地识别运行环境")
    inputs, params = flow._local_asr_binding(settings, cancelled=cancelled)
    local = inputs.get("local_gsv_source")
    source = local or inputs["asr_runtime"]
    app = get_app_paths()
    with tempfile.TemporaryDirectory(prefix="desk-asr-", dir=app.ensure_directory(app.temp_dir)) as temp:
        private = Path(temp)
        (private / "scratch").mkdir()
        if report:
            report("正在读取选区音频" if selection else "正在读取整段音频")
        render_material(material, private / "selection.wav", selection=selection, cancelled=cancelled, encoding="pcm_s16le")
        language = params.get("language") or "auto"
        resolved = {**params, "language": language, "project_language": language, "expected_language": language,
                    "gsv_root": source["root"], "standalone_asr": not local, "local_gsv_source": local,
                    "ffmpeg": str(get_tool_paths().export_ffmpeg)}
        if report:
            report("正在本地识别选区" if selection else "正在本地识别整段")
        result = run_selection(source, resolved, private, cancelled, report)
    return {**result, "engine": params["engine"], "model": params["model_path"],
            "runtime": "local_gsv" if local else "standalone"}



def translate_batch(rows, language, device, cancelled, report):
    if language not in LANGUAGES or not rows:
        raise ValueError("请先填写原文并选择目标语种。")
    component = component_state()
    if not component["ready"]:
        raise ValueError(component.get("detail") or "请到设置 → 其他组件导入离线翻译组件。")
    if component["managed"]:
        from .translation_runtime import translate
        return translate(Path(component["model"]), rows, LANGUAGES[language], device, cancelled, report)
    if device != "auto" or len(rows) != 1:
        raise ValueError("手动关联的旧运行器仅支持单行自动模式，请导入离线翻译组件。")
    status = {"backend": "legacy", "reason": "旧版手动运行器，设备未核实"}
    report({**status, "phase": "loading"})
    result = translate_text(rows[0]["text"], language, cancelled)
    row = {"id": rows[0]["id"], "text": result["text"], "error": ""}
    report({**status, "phase": "row", **row})
    return {**status, "rows": [row]}


def translate_text(text, language, cancelled):
    component = component_state()
    if component["managed"]:
        result = translate_batch([{"id": "0", "text": text}], language, "auto", cancelled, lambda event: None)
        row = result["rows"][0]
        if row["error"]:
            raise ValueError(row["error"])
        return {"text": row["text"], "language": language, "model": MODEL_NAME}
    if not component["ready"]:
        missing = [name for name,key in (("llama.cpp", "runtime_found"), ("Qwen GGUF", "model_found"))
                   if not component[key]]
        raise ValueError("尚未配置 " + "、".join(missing) + "，请到设置 → 其他组件选择文件。")
    if language not in LANGUAGES or not text.strip():
        raise ValueError("请校对原文并选择中文、英文或日语。")
    app = get_app_paths()
    with tempfile.TemporaryDirectory(prefix="desk-translation-", dir=app.ensure_directory(app.temp_dir)) as temp:
        private = Path(temp)
        # Qwen3's non-thinking chat prefix closes the empty reasoning block before generation.
        content = text.replace("<|", "＜|")
        prompt = (f"<|im_start|>system\nTranslate the user text faithfully into {LANGUAGES[language]}. "
                  "Output only the translation, without commentary or quotation marks. /no_think<|im_end|>\n"
                  f"<|im_start|>user\n{content}<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n")
        file = private / "prompt.txt"
        file.write_text(prompt, encoding="utf-8")
        cmd = [component["executable"], "-m", component["model"], "-f", str(file), "-no-cnv",
               "--simple-io", "--no-display-prompt", "--no-escape", "--no-perf", "-n", "-1"]
        env = {key:value for key,value in app.child_environment().items()
               if not key.startswith("LLAMA_ARG_")}
        env["HF_HUB_OFFLINE"] = "1"
        output = run_owned(cmd, private, env, cancelled)
    if "</think>" in output:
        output = output.split("</think>", 1)[1]
    output = re.sub(r"\s*\[end of text\]\s*$", "", output).strip()
    if not output or "<think>" in output or "<|im_" in output:
        raise ValueError("本地模型没有返回有效译文。")
    return {"text": output, "language": language, "model": Path(component["model"]).name}
