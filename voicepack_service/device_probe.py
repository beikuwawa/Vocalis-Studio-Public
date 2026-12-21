"""服务侧设备探测（M4.5）：把 Widgets 的 DeviceInventoryCoordinator 搬进服务进程。

为什么搬：M2 的 `train.device.inventory` 是**客户端注入**（测试与无探测期可用），
真实用户机上的探测原本跑在 Widgets 进程。M5 删 Widgets 后，探测必须由服务发起，
否则批量提示 / 设备门 / 需确认迁移都拿不到真实库存。

纪律（与 `voicepack_ui/device_controls.py:361` 同口径）：
- **一次只跑一个**探测进程；队列里只保留最新一次请求；
- **模型任务运行中不探测**（`busy_check` 为真时排队，任务结束再跑）——探测本身
  会 import torch，与训练抢显存；
- 60 秒超时直接 kill，错误原文回给上层（`device_probe_timeout`）；
- 结果按 `(runtime_python, version)` 缓存，`force=False` 时直接回缓存；
- 探测器可注入（`runner`）：测试用同步替身，生产走 QProcess。

输出校验与 Widgets 一致：必须是 dict 且 `devices` 为 list；`interpreter`（若给出）
必须等于本次 runtime_python，否则视为坏结果（防止解释器漂移导致库存错配）。
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from voicepack_backend.worker_entries import worker_script
from typing import Callable

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Signal

PROBE_TIMEOUT_MS = 60000


class DeviceProbe(QObject):
    """一次一个设备探测进程（见模块文档）。"""

    completed = Signal(str, str, object, str)  # key, version, inventory, error
    progress = Signal(str, str)

    def __init__(self, *, busy_check: Callable[[], bool] | None = None,
                 runner: Callable[[str], tuple[dict, str]] | None = None,
                 bundle_resolver: Callable[[str], object] | None = None,
                 timeout_ms: int = PROBE_TIMEOUT_MS, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._busy_check = busy_check
        self._runner = runner
        self._bundle_resolver = bundle_resolver
        self._timeout_ms = timeout_ms
        self._cache: dict[str, dict] = {}
        self._runtime_cache_inputs: dict[str, tuple] = {}
        self._active: tuple[str, str, dict] | None = None  # key, version, bundle
        self._pending: tuple[str, str] | None = None
        self._process: QProcess | None = None
        self._stdout = bytearray()
        self._stderr = bytearray()
        self._timeout_error = ""
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(timeout_ms)
        self._timer.timeout.connect(self._on_timeout)
        self._retry = QTimer(self)
        self._retry.setSingleShot(True)
        self._retry.setInterval(1000)
        self._retry.timeout.connect(self._pump)

    # ---------------------------------------------------------------- 对外

    def request(self, version: str, *, force: bool = False) -> dict:
        """请求一次探测。返回 `{state, key, version[, error]}`。

        state 取值：`started`（已发起）/ `cached`（命中缓存）/ `shared`（同一 key
        正在跑）/ `queued`（上一个还没收尾，本次排队）/ `deferred`（有模型任务在跑）/
        `unavailable`（没有可用运行时，`error` 给原文）。
        """
        try:
            bundle = self._resolve(version)
            key = self._key(version, bundle)
            python = Path(bundle.runtime_python)
            script = worker_script("devices")
            if not python.is_file() or not script.is_file():
                raise ValueError("设备检测缺少当前GSV解释器或devices.py。")
        except (OSError, ValueError) as exc:
            return {"state": "unavailable", "key": "unavailable|" + str(version),
                    "version": str(version), "error": str(exc)}
        current = self._active
        if current is not None and current[0] == key:
            self.progress.emit(key, "正在检测当前GSV运行时；不会加载语音模型。")
            return {"state": "shared", "key": key, "version": version}
        if key in self._cache and not force:
            cached = dict(self._cache[key])
            QTimer.singleShot(0, lambda: self.completed.emit(key, version, cached, ""))
            return {"state": "cached", "key": key, "version": version}
        if current is not None or self._process is not None:
            self._pending = (key, version)
            return {"state": "queued", "key": key, "version": version}
        if self._busy():
            self._pending = (key, version)
            self._retry.start()
            return {"state": "deferred", "key": key, "version": version}
        self._start(key, version, bundle)
        return {"state": "started", "key": key, "version": version}

    @staticmethod
    def _runtime_inputs(bundle, inventory):
        paths = (Path(bundle.runtime_python), Path(bundle.baseline_path),
                 Path(inventory["torch_source"]),
                 worker_script("devices"))
        stamps = []
        for path in paths:
            stat = path.stat()
            stamps.append((str(path.resolve()), stat.st_size, stat.st_mtime_ns))
        return str(Path(bundle.source_root).resolve()), tuple(stamps)

    def cached_inventory(self, bundle, selection):
        # Multi-GPU Auto ranks current free memory, so it keeps its fresh probe.
        if self._active is not None:
            return None
        python = Path(bundle.runtime_python).resolve()
        for key, inputs in self._runtime_cache_inputs.items():
            inventory = self._cache.get(key)
            if not inventory or Path(inventory["interpreter"]).resolve() != python:
                continue
            if (selection.get("mode", "auto") == "auto"
                    and (len(inventory["devices"]) != 1 or inventory["devices"][0].get("verified") is not True)):
                continue
            try:
                if self._runtime_inputs(bundle, inventory) != inputs:
                    continue
            except OSError:
                continue
            return copy.deepcopy(inventory)
        return None

    def cache_clear(self) -> None:
        self._cache.clear()
        self._runtime_cache_inputs.clear()

    def cancel_all(self) -> None:
        if self._process is not None:
            self._process.kill()
        self._pending = None
        self._retry.stop()
        self._timer.stop()

    # ---------------------------------------------------------------- 内部

    def _busy(self) -> bool:
        if self._busy_check is None:
            return False
        try:
            return bool(self._busy_check())
        except Exception:
            return False

    @staticmethod
    def _bundle(version: str):
        from voicepack_backend.bundles import resolve_bundle

        return resolve_bundle(version)

    def _resolve(self, version: str):
        resolver = self._bundle_resolver or self._bundle
        return resolver(version)

    @staticmethod
    def _key(version: str, bundle) -> str:
        local = getattr(bundle, "local_source", None) or {}
        return "|".join((str(Path(bundle.runtime_python).resolve()), str(version), local.get("identity", "")))

    def _start(self, key: str, version: str, bundle) -> None:
        self._active = (key, version, bundle)
        self._stdout.clear()
        self._stderr.clear()
        self._timeout_error = ""
        self.progress.emit(key, "正在检测当前GSV解释器、PyTorch和真实CUDA显卡（最长60秒）。")
        if self._runner is not None:
            QTimer.singleShot(0, lambda: self._finish_runner(key, version))
            return
        script = worker_script("devices")
        from voicepack_backend.application_paths import get_app_paths

        process = QProcess(self)
        environment = QProcessEnvironment()
        app_paths = get_app_paths()
        for name, value in app_paths.child_environment().items():
            environment.insert(name, value)
        local_source = getattr(bundle, "local_source", None)
        if local_source:
            from voicepack_backend.portable_runtime import runtime_path

            environment.insert("PATH", runtime_path(bundle.source_root, local_source=local_source))
            for name in ("PYTHONPATH", "PYTHONHOME", "CONDA_PREFIX", "VIRTUAL_ENV"):
                environment.remove(name)
            process.setWorkingDirectory(str(app_paths.temp_dir))
            arguments = ["-I", "-B", "-X", "utf8=0", str(script), "--probe", "--local-source",
                         json.dumps(local_source, ensure_ascii=True)]
        else:
            process.setWorkingDirectory(str(script.parent.parent))
            arguments = ["-I", "-B", "-X", "utf8", str(script), "--probe", "--gsv-root", str(bundle.source_root)]
        process.setProcessEnvironment(environment)
        process.readyReadStandardOutput.connect(
            lambda: self._stdout.extend(bytes(process.readAllStandardOutput())))
        process.readyReadStandardError.connect(
            lambda: self._stderr.extend(bytes(process.readAllStandardError())))
        process.finished.connect(self._on_process_finished)
        process.errorOccurred.connect(self._on_process_error)
        self._process = process
        self._timer.start()
        process.start(str(bundle.runtime_python), arguments)

    def _finish_runner(self, key: str, version: str) -> None:
        inventory, error = ({}, "探测器未返回结果")
        try:
            inventory, error = self._runner(version)
        except Exception as exc:  # 替身异常按探测失败处理
            inventory, error = {}, str(exc)
        self._finish(key, version, inventory or {}, error or "")

    def _on_timeout(self) -> None:
        if self._process is not None:
            self._timeout_error = "设备检测超过60秒，已停止；请重新检测或明确选择CPU。"
            self._process.kill()

    def _on_process_error(self, error) -> None:
        if self._process is not None and error == QProcess.ProcessError.FailedToStart:
            self._timeout_error = "设备检测启动失败：" + self._process.errorString()
            self._on_process_finished(-1, QProcess.ExitStatus.CrashExit)

    def _on_process_finished(self, code, status) -> None:
        process, self._process = self._process, None
        self._timer.stop()
        if process is not None:
            self._stdout.extend(bytes(process.readAllStandardOutput()))
            self._stderr.extend(bytes(process.readAllStandardError()))
        current = self._active
        if current is None:
            return
        key, version, bundle = current
        inventory, error = {}, self._timeout_error
        try:
            if error:
                raise ValueError(error)
            if code != 0 or status != QProcess.ExitStatus.NormalExit:
                detail = bytes(self._stderr).decode("utf-8", "replace")[-4000:]
                try:
                    tail = bytes(self._stdout).decode("utf-8", "replace").strip().splitlines()[-1]
                    detail = json.loads(tail).get("error") or detail
                except (ValueError, IndexError, AttributeError):
                    pass
                raise ValueError(detail or "设备检测进程退出码：%s" % code)
            output = bytes(self._stdout).decode("utf-8", "replace").strip()
            try:
                inventory = json.loads(output)
            except ValueError:
                inventory = json.loads(output.splitlines()[-1])
            if not isinstance(inventory, dict) or not isinstance(inventory.get("devices"), list):
                raise ValueError("设备检测返回格式无效。")
            interpreter = inventory.get("interpreter")
            if isinstance(interpreter, str) and interpreter:
                if Path(interpreter).resolve() != Path(bundle.runtime_python).resolve():
                    raise ValueError("设备检测返回的解释器与会话不一致。")
        except (ValueError, IndexError, AttributeError) as exc:
            inventory, error = {}, str(exc)
        self._finish(key, version, inventory, error, process=process)

    def _finish(self, key: str, version: str, inventory: dict, error: str,
                process=None) -> None:
        active, self._active = self._active, None
        self._runtime_cache_inputs.pop(key, None)
        if not error and inventory:
            self._cache[key] = dict(inventory)
            # Only a completed real probe can supply resident routing hints.
            if process is not None and active is not None:
                self._runtime_cache_inputs[key] = self._runtime_inputs(active[2], inventory)
        self.completed.emit(key, version, dict(inventory), error)
        self._pump()

    def _pump(self) -> None:
        pending, self._pending = self._pending, None
        if pending is None or self._active is not None or self._process is not None:
            return
        key, version = pending
        if self._busy():
            self._pending = pending
            self._retry.start()
            return
        try:
            bundle = self._resolve(version)
        except (OSError, ValueError) as exc:
            self.completed.emit(key, version, {}, str(exc))
            return
        if key in self._cache:
            cached = dict(self._cache[key])
            QTimer.singleShot(0, lambda: self.completed.emit(key, version, cached, ""))
            return
        self._start(key, version, bundle)
