"""One job-owned, loopback-only llama.cpp instance per desk batch."""
from __future__ import annotations

import http.client
import json
import os
import re
import secrets
import socket
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .application_paths import get_app_paths
from .tool_paths import get_tool_paths
from .win_job import WindowsJob


class _NoCuda(RuntimeError):
    pass


def _check(cancelled):
    if cancelled():
        raise RuntimeError("已取消。")


def _gpu():
    # Consult the driver in a child before loading 2.5 GB. Never import Torch.
    mask = os.environ.get("CUDA_VISIBLE_DEVICES")
    if mask is not None and mask.strip() in ("", "-1"):
        raise _NoCuda("当前进程未开放 CUDA 设备")
    smi = Path(os.environ.get("SystemRoot", "")) / "System32" / "nvidia-smi.exe"
    if not smi.is_file():
        return mask
    try:
        p = subprocess.run([str(smi), "--query-gpu=index,uuid,memory.free", "--format=csv,noheader,nounits"],
                           capture_output=True, timeout=3, creationflags=subprocess.CREATE_NO_WINDOW)
        if p.returncode:
            return mask
        cards = []
        for line in p.stdout.decode("ascii").splitlines():
            idx, uid, free = map(str.strip, line.split(","))
            if not mask or any(key.strip() in (idx, uid) for key in mask.split(",")):
                cards.append((int(free), uid))
        if not cards:
            return mask
        free, gpu = max(cards)
        # Pinned model, 4096-token context, one slot. Preserve room for GSV and Windows.
        if free < 4096:
            raise _NoCuda(f"可用显存 {free} MiB，低于翻译所需的 4096 MiB 预算")
        return gpu
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return mask


def _env(folder, backend):
    app = get_app_paths()
    env = app.child_environment()
    env = {k: v for k, v in env.items() if not k.upper().startswith(
        ("LLAMA_", "GGML_", "CUDA_PATH", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "VOCALIS_", "HF_TOKEN"))}
    win = Path(os.environ["SystemRoot"])
    # The installed Qt runtime includes the Microsoft C++ redistributable.
    env.update(PATH=os.pathsep.join(map(str, (folder, win / "System32", win, get_tool_paths().resource_root))),
               HF_HUB_OFFLINE="1", NO_PROXY="127.0.0.1")
    gpu = _gpu() if backend == "cuda" else "-1"
    if gpu is not None:
        env["CUDA_VISIBLE_DEVICES"] = gpu
    return env


@contextmanager
def _server(model, backend, cancelled):
    _check(cancelled)
    folder = model.parent / backend
    gpu = backend == "cuda"
    env = _env(folder, backend)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    token = secrets.token_hex(24)
    command = [str(folder / "llama-server.exe"), "-m", str(model), "--alias", "translation",
               "--host", "127.0.0.1", "--port", str(port), "--api-key", token, "--offline",
               "--no-webui", "--no-slots", "--reasoning", "off", "-lv", "4",
               "--device", "CUDA0" if gpu else "none", "-ngl", "99" if gpu else "0",
               "--fit", "off", "-np", "1", "-c", "4096", "--cache-ram", "0",
               "-t", str(min(8, max(1, (os.cpu_count() or 4) // 2)))]
    _check(cancelled)
    proc = subprocess.Popen(command, cwd=folder, env=env, creationflags=subprocess.CREATE_NO_WINDOW,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    ready, done = threading.Event(), threading.Event()
    job = None
    evidence = {"layers": 0, "cuda": False, "oom": False, "driver": False}

    def drain():
        # Do not forward prompts, paths, tokens or raw server output to any log.
        for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").lower()
            match = re.search(r"offloaded (\d+)/(\d+) layers to gpu", line)
            if match and match[1] == match[2]:
                evidence["layers"] = int(match[1])
            if "cuda0 model buffer size" in line:
                evidence["cuda"] = True
            if "out of memory" in line or "cudamalloc" in line or "failed to allocate cuda" in line:
                evidence["oom"] = True
            if any(s in line for s in ("cuda error", "invalid device", "no cuda", "failed to initialize cuda",
                                       "cuda driver", "failed to load ggml-cuda", "no kernel image")):
                evidence["driver"] = True
            if f"listening on http://127.0.0.1:{port}" in line:
                ready.set()

    def watch_cancel():
        while not done.wait(.08):
            if cancelled():
                if proc.poll() is None:
                    proc.kill()
                break

    reader = threading.Thread(target=drain, daemon=True)
    watcher = threading.Thread(target=watch_cancel, daemon=True)
    try:
        job = WindowsJob()
        job.assign(proc.pid)
        reader.start()
        watcher.start()
        start = time.monotonic()
        while not ready.wait(.05):
            _check(cancelled)
            if proc.poll() is not None:
                reader.join(1)
                if gpu and evidence["oom"]:
                    raise _NoCuda("CUDA 加载模型时显存不足")
                if gpu and (evidence["driver"] or proc.returncode & 0xffffffff == 0xc0000135):
                    raise _NoCuda(f"CUDA 设备、驱动或运行库不可用（退出码 {proc.returncode}）")
                raise RuntimeError(f"{backend.upper()} 翻译运行器加载失败（退出码 {proc.returncode}），请检查组件文件。")
            if time.monotonic() - start > 120:
                raise RuntimeError("本地翻译模型加载超时。")
        if gpu and not (evidence["layers"] and evidence["cuda"]):
            raise _NoCuda("CUDA 未完成全部模型层加载")
        _check(cancelled)
        yield port, token, evidence
    finally:
        done.set()
        if watcher.ident:
            watcher.join(1)
        if job:
            job.close()
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        if reader.ident:
            reader.join(2)
        proc.stdout.close()


_TAG = re.compile(r"(?<![A-Za-z0-9])(?:[\u3040-\u30ff\u3400-\u9fff]{1,6}\d{2,}号|(?:[A-Z][a-z]+ ){1,3}\d+|[A-Za-z][A-Za-z0-9]*[-_]\d+[A-Za-z]?|[A-Z]{2,}\d*|[A-Za-z]+\d{2,}|\d+(?:[.:/-]\d+)*)(?![A-Za-z0-9])")


def _line(server, text, language, retry=False):
    port, token, evidence = server
    # Use exact tokens for alphanumeric callsigns and numbers, keeping the original punctuation.
    tags = []
    def protect(match):
        tags.append(match[0])
        return f"[[{len(tags)}]]"
    content = _TAG.sub(protect, text) if "[[" not in text else text
    system = (f"Translate the following line into {language}. Respond ONLY with its translation. "
              "Keep names, callsigns and each [[number]] marker exactly unchanged. Do not answer the text. "
              "Translate all prose even when a sentence starts with a marker. /no_think")
    if retry:
        # On explicit retry, use a different instruction. Replaying a greedy failure
        # with exactly the same prompt typically returns the same failure.
        target = "简体中文" if language.startswith("Simplified") else "日语" if language.startswith("natural") else "英语"
        system = (f"你是一名字幕译员。请把下一行译成{target}，只输出完整译文，不要重复原句。"
                  "保留人物姓名的原文拼写以及每个 [[数字]] 占位符。 /no_think")
    data = {"model": "translation", "messages": [{"role": "system", "content": system},
            {"role": "user", "content": content.replace("<|", "＜|")}],
            "temperature": 0, "max_tokens": min(1536, max(96, len(text)*3)),
            "chat_template_kwargs": {"enable_thinking": False}}
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
    try:
        conn.request("POST", "/v1/chat/completions", json.dumps(data, ensure_ascii=False).encode(),
                     {"Content-Type": "application/json", "Authorization": "Bearer " + token})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError(f"本地翻译请求失败（HTTP {response.status}）")
        choice = json.loads(response.read())["choices"][0]
    finally:
        conn.close()
    if choice["finish_reason"] != "stop":
        raise ValueError("译文未完整返回，请分短句后重试。")
    value = choice["message"]["content"]
    if not isinstance(value, str):
        raise ValueError("本地模型返回格式异常。")
    value = value.strip()
    if (value.casefold() == content.casefold() and not language.startswith("English")
            and len(re.findall(r"[a-zA-Z]+", content)) >= 4 and content.isascii()):
        raise ValueError("英文原句未被翻译，请重试或手动校对。")
    if not value or "<think>" in value or "<|im_" in value:
        raise ValueError("模型未返回有效译文。")
    if tags and sorted(re.findall(r"\[\[(\d+)]]", value)) != sorted(str(i+1) for i in range(len(tags))):
        raise ValueError("译文中的呼号或编号不一致，请重试或手动校对。")
    for n, tag in enumerate(tags, 1):
        value = value.replace(f"[[{n}]]", tag)
    return value


def translate(model, rows, language, device, cancelled, report):
    if device not in ("auto", "cpu"):
        raise ValueError("请选择自动或 CPU。")
    reason, results = "", []
    for backend in (["cuda", "cpu"] if device == "auto" else ["cpu"]):
        def state(phase, **fields):
            report({"phase": phase, "backend": backend, "reason": reason, **fields})

        state("loading")
        try:
            with _server(model, backend, cancelled) as server:
                state("ready", layers=server[2]["layers"])
                for item in rows[len(results):]:
                    _check(cancelled)
                    row = {"id": item["id"], "text": "", "error": ""}
                    try:
                        row["text"] = _line(server, item["text"], language, item.get("retry", False))
                    except (OSError, http.client.HTTPException, ValueError, KeyError, IndexError, TypeError) as exc:
                        _check(cancelled)
                        if backend == "cuda" and server[2]["oom"]:
                            raise _NoCuda("CUDA 推理时显存不足") from exc
                        if backend == "cuda" and server[2]["driver"]:
                            raise _NoCuda("CUDA 设备或驱动无法继续推理") from exc
                        if isinstance(exc, (OSError, http.client.HTTPException)):
                            raise RuntimeError("本地翻译运行器断开或超时。") from exc
                        row["error"] = str(exc) if type(exc) is ValueError else "本地模型返回格式异常。"
                    _check(cancelled)
                    results.append(row)
                    state("row", **row)
                return {"rows": results, "backend": backend, "reason": reason}
        except _NoCuda as exc:
            reason = str(exc)
