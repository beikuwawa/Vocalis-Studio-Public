"""工具枢纽 · 工具包管理（原 `voicepack_ui/tool_packages_dialog.py` 的服务侧）。

功能对齐旧对话框：注册表四态列表 + 版本 + 原因、ZIP 静态检查（trust + hashes，
不执行包内代码）、安装、启用/禁用、切换版本、卸载、「恢复中断」、忙门、取消。

`PackageInspection` 是**进程内凭据**（持有已校验的文件句柄），所以检查结果只留
服务侧，过 IPC 的只有投影；安装用同一个 inspection_id 复用凭据，避免「检查完再
重新解一遍」。安装/卸载/恢复都是作业（会写 `tool/` 树，秒级到分钟级）。
"""

from __future__ import annotations

import uuid
import time

from voicepack_service.project_ops import ProjectOpsError
from voicepack_service.tools_job import JobRunner

#: 同时在服务侧保留的检查凭据数量上限（每个持有一个文件句柄）。
INSPECTION_KEEP = 4


def _progress_adapter(progress):
    started = time.monotonic()
    def callback(info):
        info = info or {}
        total = info.get("total_bytes") or info.get("total") or 0
        done = info.get("current_bytes", 0) if info.get("total_bytes") else info.get("current", info.get("done", 0))
        ratio = (done / total) if total else 0.0
        phase = str(info.get("phase") or info.get("stage") or "")
        check_total = info.get("check_total", 0)
        if phase == "preparing_publish" and check_total:
            ratio = info.get("checked_files", 0) / check_total
        progress(ratio, phase,
                 current=info.get("current", 0), total=info.get("total", 0),
                 current_bytes=info.get("current_bytes", 0), total_bytes=info.get("total_bytes", 0),
                 checked_files=info.get("checked_files", 0), check_total=check_total,
                 determinate=(bool(check_total) if phase == "preparing_publish" else
                              bool(total) and phase not in ("registering", "checking_existing")),
                 elapsed_s=round(time.monotonic() - started, 1))

    return callback


class ToolPackagesOps:
    def __init__(self, *, busy_check=None, settings_directory=None) -> None:
        self._busy_check = busy_check
        self._settings_directory = settings_directory
        self._emit = None
        self._runner = JobRunner(self._forward, "tools.packages")
        self._inspections = {}
        self._last = {}

    # ---- 事件 ----
    def bind_events(self, emit):
        self._emit = emit

    def _forward(self, op, payload):
        self._last = dict(payload)
        if self._emit is not None:
            self._emit(op, payload)

    def _event(self, payload):
        self._last = dict(payload)
        if self._emit is not None:
            self._emit("tools.packages.state", payload)

    # ---- 公共 ----
    def _paths(self):
        from voicepack_backend.tool_paths import get_tool_paths

        return get_tool_paths()

    def _trust(self):
        # 受信源清单是后端判 installable 的输入（tool_packages.py:596 bool(trust) and compatible）。
        # 旧对话框传 self.trust（tool_packages_dialog.py:148-149,176）；不传就等于把
        # 「安装」这条路彻底关死：inspect 结果恒 installable=False。
        return self._paths().tool_trust_path

    def _in_use(self):
        if self._busy_check is None:
            return False
        try:
            return bool(self._busy_check())
        except Exception:  # noqa: BLE001 - 忙门查询失败按「忙」处理，宁可不装
            return True

    def _require_idle(self):
        if self._in_use():
            raise ProjectOpsError("tools_packages_busy", {})

    def _invalidate_pending_warm(self) -> None:
        """写 `tool/` 树之前作废推理会话的预热请求（旧 dialog 同语义）。

        注意：`get_task_manager()` 是 GUI（QtWidgets）侧单例，本服务进程是
        QCoreApplication 且禁用 QtWidgets，所以这里通常取不到——取不到就跳过，
        不能因为拿不到而阻断写入。服务侧真正的任务管理器在 training_ops 里，
        与这里是两条独立通道。
        """
        try:
            from voicepack_backend.gsv_task_manager import get_task_manager

            resident = getattr(get_task_manager(), "_resident", None)
            if resident is not None:
                resident.pending_warm = None
        except Exception:  # noqa: BLE001 - 取不到管理器＝本次会话没有可作废的预热
            pass

    def overview(self) -> dict:
        from voicepack_backend import tool_packages

        try:
            paths = self._paths()
            registry = tool_packages.read_registered_tools(
                paths.packages_root, trusted_sources=paths.tool_trust_path, verify_files=False)
            journals = tool_packages.read_installation_journals(paths.packages_root)
        except Exception as exc:  # noqa: BLE001
            raise ProjectOpsError("tools_packages_failed", {"detail": str(exc)}) from exc
        rows = []
        for tool_id, row in sorted((registry.get("tools") or {}).items()):
            # 后端 installed_versions 是 {package_id: 记录} 的字典（tool_packages.py:1061）。
            # 旧对话框是**每条版本一行**，状态四取一（tool_packages_dialog.py:153-157）：
            #   当前·执行前预检 / 已禁用 / 保留版本 / 已卸载·文件保留。
            # 旧写法 [str(v) for v in versions] 只拿到 key，第四态与版本号一起丢了。
            versions = row.get("installed_versions") or {}
            active = str(row.get("active") or "")
            enabled = bool(row.get("enabled"))
            version_rows = []
            for package_id, record in sorted(versions.items()):
                if not isinstance(record, dict):
                    continue
                if record.get("uninstalled_at"):
                    state = "uninstalled"
                elif str(package_id) == active and enabled:
                    state = "active"
                elif str(package_id) == active:
                    state = "disabled"
                else:
                    state = "retained"
                version_rows.append({
                    "package_id": str(package_id),
                    "version": str(record.get("version") or ""),
                    "state": state,
                    "uninstalled": True if record.get("uninstalled_at") else False,
                    "active": str(package_id) == active,
                })
            rows.append({
                "tool_id": str(tool_id),
                "registered": bool(row.get("registered")),
                "enabled": enabled,
                "active": active,
                "available": bool(row.get("available")),
                "capabilities": [str(item) for item in (row.get("capabilities") or [])],
                "versions": version_rows,
                "installed_versions": [item["package_id"] for item in version_rows],
                "reason": str(row.get("reason") or ""),
            })
        return {"items": rows, "count": len(rows), "root": str(paths.packages_root),
                "revision": int(registry.get("revision") or 0),
                "journals": [
                    {"transaction_id": str(row.get("transaction_id") or ""),
                     "state": str(row.get("state") or ""),
                     "error": str(row.get("error") or "")}
                    for row in journals[:20]
                ],
                "journal_count": len(journals),
                "inUse": self._in_use(), "busy": self._runner.running()}

    def journals(self) -> dict:
        from voicepack_backend import tool_packages

        rows = tool_packages.read_installation_journals(self._paths().packages_root)
        return {"items": [
            {"transaction_id": str(row.get("transaction_id") or ""),
             "state": str(row.get("state") or ""),
             "error": str(row.get("error") or "")}
            for row in rows[:20]
        ], "count": len(rows)}

    def state(self) -> dict:
        return dict(self._last)

    # ---- 检查（作业） ----
    def inspect(self, payload: dict) -> dict:
        archive = str(payload.get("path") or "").strip()
        if not archive:
            raise ProjectOpsError("bad_params", {"field": "path"})
        from pathlib import Path

        if not Path(archive).is_file():
            raise ProjectOpsError("tools_packages_archive_missing", {"path": archive})

        def work(progress, cancelled):
            from voicepack_backend import tool_packages

            receipt = tool_packages.inspect_package(
                Path(archive), trusted_sources=self._trust(),
                cancel=cancelled, progress=_progress_adapter(progress))
            details = dict(receipt._details)
            inspection_id = uuid.uuid4().hex
            self._inspections[inspection_id] = receipt
            while len(self._inspections) > INSPECTION_KEEP:
                old_id = next(iter(self._inspections))
                self._close(old_id)
            return {"inspection_id": inspection_id,
                    "projection": self._projection(details)}

        return self._runner.start("inspect", work)

    def _projection(self, report: dict) -> dict:
        manifest = report.get("manifest") or {}
        platform_info = manifest.get("platform") or {}
        return {
            "archive": str(report.get("archive") or ""),
            "archive_sha256": str(report.get("archive_sha256") or "")[:16],
            "tool_id": str(manifest.get("tool_id") or ""),
            "version": str(manifest.get("version") or ""),
            "model_versions": list((manifest.get("host_binding") or {}).get("versions") or []),
            "python_version": str((manifest.get("runtime") or {}).get("python_version") or ""),
            "asr_engines": list((manifest.get("host_binding") or {}).get(
                "asr_engines", ["faster_whisper", "funasr"])) if "asr" in manifest.get("capabilities", []) else [],
            "platform": "%s / %s" % (
                ",".join(platform_info.get("os") or []),
                ",".join(platform_info.get("arch") or [])),
            "file_count": int(report.get("file_count") or 0),
            "total_bytes": int(report.get("total_bytes") or 0),
            "trusted": bool(report.get("trusted")),
            "compatible": bool(report.get("compatible")),
            "installable": bool(report.get("installable")),
            # publisher 只认外部白名单的可信来源（tool_packages.py:440 明确不信
            # manifest 自报的发布者）；未受信任时留空，由界面显示「未登记来源」。
            "publisher": str(((report.get("trust") or {}).get("publisher")) or ""),
            "source": str(((report.get("trust") or {}).get("source")) or ""),
            "reason": str(report.get("reason") or ""),
        }

    def close_inspection(self, payload: dict) -> dict:
        return {"closed": self._close(str(payload.get("inspection_id") or ""))}

    def _close(self, inspection_id: str) -> bool:
        from voicepack_backend import tool_packages

        receipt = self._inspections.pop(inspection_id, None)
        if receipt is None:
            return False
        try:
            tool_packages.close_inspection(receipt)
        except Exception:  # noqa: BLE001 - 句柄已失效不算失败
            pass
        return True

    # ---- 写操作 ----
    def install(self, payload: dict) -> dict:
        inspection_id = str(payload.get("inspection_id") or "")
        receipt = self._inspections.get(inspection_id)
        if receipt is None:
            raise ProjectOpsError("tools_packages_inspection_missing", {})
        self._require_idle()
        self._invalidate_pending_warm()
        force = bool(payload.get("force"))

        def work(progress, cancelled):
            from voicepack_backend import tool_packages

            try:
                result = tool_packages.install_package(
                    receipt._details["archive"], self._paths().packages_root,
                    confirmed=True, trusted_sources=self._trust(), inspection=receipt,
                    force=force, cancel=cancelled, progress=_progress_adapter(progress),
                    in_use=lambda *_: self._in_use())
            except tool_packages.ToolPackageConflict as exc:
                # 同版本不同内容：不是失败而是需要用户显式决定。凭据不释放，
                # 界面点「强制覆盖」时用同一个 inspection_id 带 force=true 重试。
                raise ProjectOpsError("tools_packages_conflict",
                                      {"versions": [str(v) for v in exc.versions],
                                       "detail": str(exc)}) from exc
            self._close(inspection_id)
            return {"tool_id": str((result or {}).get("tool_id") or ""),
                    "package_id": str((result or {}).get("package_id") or ""),
                    "operation": "install"}

        return self._runner.start("install", work)

    def uninstall(self, payload: dict) -> dict:
        tool_id = str(payload.get("tool_id") or "")
        package_id = str(payload.get("package_id") or "")
        if not tool_id or not package_id:
            raise ProjectOpsError("bad_params", {"field": "tool_id"})
        self._require_idle()
        self._invalidate_pending_warm()

        def work(progress, cancelled):
            from voicepack_backend import tool_packages

            tool_packages.uninstall_tool_version(
                self._paths().packages_root, tool_id, package_id, confirmed=True,
                in_use=lambda *_: self._in_use())
            return {"tool_id": tool_id, "package_id": package_id, "operation": "uninstall"}

        return self._runner.start("uninstall", work)

    def recover(self, payload: dict) -> dict:
        transaction_id = str(payload.get("transaction_id") or "")
        if not transaction_id:
            raise ProjectOpsError("bad_params", {"field": "transaction_id"})
        self._require_idle()
        self._invalidate_pending_warm()

        def work(progress, cancelled):
            from voicepack_backend import tool_packages

            tool_packages.recover_installation(
                self._paths().packages_root, transaction_id, confirmed=True,
                trusted_sources=self._trust(),
                cancel=cancelled, progress=_progress_adapter(progress),
                in_use=lambda *_: self._in_use())
            return {"transaction_id": transaction_id, "operation": "recover"}

        return self._runner.start("recover", work)

    def activate(self, payload: dict) -> dict:
        tool_id = str(payload.get("tool_id") or "")
        package_id = str(payload.get("package_id") or "")
        if not tool_id or not package_id:
            raise ProjectOpsError("bad_params", {"field": "tool_id"})
        self._require_idle()
        self._invalidate_pending_warm()
        from voicepack_backend import tool_packages

        try:
            tool_packages.select_tool_version(
                self._paths().packages_root, tool_id, package_id,
                trusted_sources=self._trust(), in_use=lambda *_: self._in_use())
        except Exception as exc:  # noqa: BLE001
            raise ProjectOpsError("tools_packages_failed", {"detail": str(exc)}) from exc
        return {"tool_id": tool_id, "package_id": package_id}

    def disable(self, payload: dict) -> dict:
        tool_id = str(payload.get("tool_id") or "")
        if not tool_id:
            raise ProjectOpsError("bad_params", {"field": "tool_id"})
        self._require_idle()
        from voicepack_backend import tool_packages

        try:
            tool_packages.set_tool_enabled(
                self._paths().packages_root, tool_id,
                bool(payload.get("enabled")), trusted_sources=self._trust(),
                in_use=lambda *_: self._in_use())
        except Exception as exc:  # noqa: BLE001
            raise ProjectOpsError("tools_packages_failed", {"detail": str(exc)}) from exc
        return {"tool_id": tool_id, "enabled": bool(payload.get("enabled"))}

    def cancel(self) -> dict:
        return self._runner.cancel()

    # ---- 路由 ----
    def handle(self, op: str, payload: dict):
        # The package protocol only accepts vocalis.gsv. Keep its existing files
        # and journal readable, with no distribution host mutating old installs.
        if op in {"tools.packages.inspect", "tools.packages.install", "tools.packages.activate",
                  "tools.packages.disable", "tools.packages.uninstall", "tools.packages.recover"}:
            raise ProjectOpsError("local_gsv_required", {})
        handlers = {
            "tools.packages.overview": lambda: self.overview(),
            "tools.packages.journals": lambda: self.journals(),
            "tools.packages.close_inspection": lambda: self.close_inspection(payload),
            "tools.packages.cancel": lambda: self.cancel(),
            "tools.packages.state": lambda: self.state(),
        }
        handler = handlers.get(op)
        return handler() if handler is not None else None
