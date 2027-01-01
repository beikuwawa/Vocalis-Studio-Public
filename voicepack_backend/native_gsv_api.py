"""Host the selected installation's API v2 inside the task manager's own GSV process."""
import ast
import http.client
import importlib
import io
import json
import os
from pathlib import Path
import runpy
import secrets
import socket
import sys
import threading
import time
from urllib.parse import urlencode
import wave

from .resident_inference import InferenceEngine, reference_identity
from .native_gsv_io import initialize_gsv_i18n, native_import_directory


class NativeApiSession(InferenceEngine):
    native_api = True

    def __init__(self, spec, work_dir):
        super().__init__(spec, work_dir)
        self.listener = self.server = self.thread = None
        self.token = secrets.token_urlsafe(24)
        self.receipt = {}
        self.server_error = None

    def _initialize_runtime(self, resolved, request):
        root = Path(resolved["gsv_root"]).resolve()
        self.entry = root / "api_v2.py"
        if not self.entry.is_file():
            raise FileNotFoundError(str(self.entry))
        sys.dont_write_bytecode = True
        sys.path[:0] = [str(root), str(root / "GPT_SoVITS"), str(root / "GPT_SoVITS/eres2net")]
        # Use the TTS class actually imported by this API; external checkpoint
        # guards must apply to the same module instance, including during startup.
        imports = ast.parse(self.entry.read_bytes(), filename=str(self.entry))
        modules = {node.module for node in ast.walk(imports) if isinstance(node, ast.ImportFrom)
                   and node.module and any(alias.name == "TTS" for alias in node.names)}
        if len(modules) != 1:
            raise ValueError(f"无法确认 {self.entry} 使用的 TTS 模块")
        with native_import_directory(root):
            initialize_gsv_i18n(root)
            self.module = importlib.import_module(modules.pop())
        Path(self.module.__file__).resolve().relative_to(root)
        self.torch = importlib.import_module("torch")
        self.counts["tts_import"] += 1

    def _construct(self, resolved, request):
        import uvicorn
        import yaml
        custom = dict(version=request["gsv_version"], device=resolved["device"], is_half=resolved["is_half"],
                      t2s_weights_path=resolved["gpt"]["path"], vits_weights_path=resolved["sovits"]["path"],
                      bert_base_path=resolved["bert_path"], cnhuhbert_base_path=resolved["ssl_path"])
        defaults = self.module.TTS_Config.default_configs
        version = custom["version"]
        # The Pro releases lower-case the initial config key. Their own VITS
        # loader selects the actual Pro architecture from the checkpoint.
        key = version if version.lower() in defaults else "v2"
        config = {"version": key, "custom": custom}
        if resolved.get("pretrained_g"):
            config[key] = dict(defaults[key], vits_weights_path=resolved["pretrained_g"])
        self.config_path = self.work_dir / "tts_infer.yaml"
        self.config_path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name == "nt":
            self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        self.listener.bind(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        previous = sys.argv
        try:
            sys.argv = [str(self.entry), "-c", str(self.config_path), "-a", "127.0.0.1", "-p", str(self.port)]
            with native_import_directory(self.entry.parent):
                api = runpy.run_path(str(self.entry), run_name="_vocalis_native_api")
        finally:
            sys.argv = previous
        app = api.get("APP")
        pipeline = api.get("tts_pipeline")
        if app is None or pipeline is None:
            raise ValueError(f"{self.entry} 未提供可核对的 APP / tts_pipeline")
        self.routes = {(route.path, method) for route in app.routes for method in (getattr(route, "methods", ()) or ())}
        if ("/tts", "POST") not in self.routes:
            raise ValueError(f"{self.entry} 缺少 POST /tts")
        schema = app.openapi()
        model_schema = schema["paths"]["/tts"]["post"]["requestBody"]["content"]["application/json"]["schema"]
        if "$ref" in model_schema:
            model_schema = schema["components"]["schemas"][model_schema["$ref"].rsplit("/", 1)[-1]]
        self.fields = set(model_schema["properties"])
        token = self.token.encode("ascii")

        async def private_app(scope, receive, send):
            if scope["type"] == "http" and dict(scope["headers"]).get(b"x-vocalis-session") != token:
                await send({"type": "http.response.start", "status": 403, "headers": []})
                await send({"type": "http.response.body", "body": b""})
                return
            await app(scope, receive, send)

        self.server = uvicorn.Server(uvicorn.Config(private_app, host="127.0.0.1", port=self.port,
                                                    access_log=False, log_config=None, workers=1))

        def serve():
            try:
                self.server.run(sockets=[self.listener])
            except BaseException as exc:
                self.server_error = exc

        self.thread = threading.Thread(target=serve, name="GSV API v2", daemon=True)
        self.thread.start()
        deadline = time.monotonic() + 15
        while not self.server.started:
            if not self.thread.is_alive() or time.monotonic() >= deadline:
                raise RuntimeError(f"{self.entry} 启动失败：{self.server_error or 'ASGI 未就绪'}")
            time.sleep(.03)
        return pipeline

    def _request(self, path, *, params=None, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=300)
        try:
            connection.request("GET" if body is None else "POST", path + ("?" + urlencode(params) if params else ""),
                               body=None if body is None else json.dumps(body).encode("utf-8"),
                               headers={"Content-Type": "application/json", "X-Vocalis-Session": self.token})
            response = connection.getresponse()
            data = response.read()
            if response.status != 200:
                raise RuntimeError(f"GSV {path} HTTP {response.status}：{data.decode('utf-8', 'replace')}")
            if body is None and json.loads(data).get("message") != "success":
                raise RuntimeError(f"GSV {path} 未确认成功：{data.decode('utf-8', 'replace')}")
            return data
        finally:
            connection.close()

    def _switch_pair(self, resolved, request):
        endpoints = (("/set_gpt_weights", "gpt"), ("/set_sovits_weights", "sovits"))
        need_restart = any((path, "GET") not in self.routes for path, _ in endpoints)
        if resolved.get("pretrained_g") and request["gsv_version"] in ("v3", "v4"):
            old = self.engine.configs.default_configs[request["gsv_version"]]["vits_weights_path"]
            need_restart |= Path(old).resolve() != Path(resolved["pretrained_g"]).resolve()
        if need_restart:
            import gc
            self.close()
            if self.thread.is_alive():
                raise RuntimeError("原生 API 尚未结束，无法安全建立新的模型会话")
            self.engine = self.server = self.thread = self.listener = None
            gc.collect()
            if resolved["device"].startswith("cuda"):
                self.torch.cuda.empty_cache()
            self.engine = self._construct(resolved, request)
            self.engine_generation += 1
            for key in ("tts_construct", "bert_load", "hubert_load"):
                self.counts[key] += 1
            if getattr(self.engine, "vocoder", None) is not None:
                self.counts["vocoder_load"] += 1
            return
        for path, role in endpoints:
            self._request(path, params={"weights_path": resolved[role]["path"]})

    def _warm_reference(self, resolved, request):
        item = resolved["items"][0]
        key = reference_identity(item, self.pair_key, self.compatibility_key, resolved["resolved_device"],
                                 self.module.splits, audio_sha256=resolved["reference_audio"]["sha256"],
                                 auxiliary_sha256=resolved.get("verified_auxiliary_sha256"))
        self.reference_cache_hit = self.reference_key == key
        if self.reference_cache_hit:
            self.engine.prompt_cache["ref_audio_path"] = item["ref_audio_path"]
        elif ("/set_refer_audio", "GET") in self.routes:
            self._request("/set_refer_audio", params={"refer_audio_path": item["ref_audio_path"]})
            self.reference_key = key
            self.counts["reference_audio"] += 1
        else:
            self.progress("reference_pending", "此 API 将在首次合成时加载参考音频")

    def acquire(self, resolved, request, progress, **kwargs):
        super().acquire(resolved, request, progress, **kwargs)
        self.configs = self.engine.configs
        if Path(self.configs.configs_path).resolve() != self.config_path:
            raise RuntimeError("原生 API 未使用本次会话的私有 YAML")
        devices = {key: str(next(getattr(self.engine, key).parameters()).device)
                   for key in ("t2s_model", "vits_model")}
        self.receipt = dict(entry=str(self.entry), python=sys.executable, cwd=os.getcwd(), pid=os.getpid(),
                            host="127.0.0.1", port=self.port, config=str(self.config_path),
                            version=self.configs.version, gpt=self.configs.t2s_weights_path,
                            sovits=self.configs.vits_weights_path, devices=devices, half=self.configs.is_half)
        return self

    def run(self, item):
        import numpy as np
        optional = {"return_fragment": False, "cfg_rate": 0., "use_cuda_graph": False, "use_flash_attention": False}
        payload = dict(item, media_type="wav", streaming_mode=False)
        unsupported = [key for key in payload if key not in self.fields and
                       (key not in optional or payload[key] != optional[key])]
        if unsupported:
            raise ValueError(f"{self.entry} 的 /tts 不支持已选参数：{', '.join(unsupported)}")
        data = self._request("/tts", body={k: v for k, v in payload.items() if k in self.fields})
        with wave.open(io.BytesIO(data), "rb") as audio:
            if audio.getnchannels() != 1 or audio.getsampwidth() != 2:
                raise ValueError("原生 /tts 返回的 WAV 不是单声道 PCM16")
            yield audio.getframerate(), np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2")

    def info(self):
        return dict(super().info(), native_api=self.receipt)

    def close(self):
        if self.server is not None:
            self.server.should_exit = True
        if self.thread is not None:
            self.thread.join(5)
        if self.listener is not None:
            self.listener.close()
