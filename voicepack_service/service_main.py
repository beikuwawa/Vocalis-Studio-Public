"""Vocalis 常驻服务：stdin/stdout 二进制帧泵 + 主线程 Qt 事件循环。

契约：docs/ipc_protocol.md §3/§4。退出码：0=干净（shutdown/EOF），
2=proto 不匹配（SystemExit），3=帧超限断连，其它=异常。
运行：python -m voicepack_service.service_main

线程拓扑（M2 第二步事件循环 spike 定稿，见 docs/frontend_m2_training.md §3）：

- 主线程（serve() 调用线程）：QCoreApplication.exec()。所有 op handler、
  TaskManager 的 QTimer/QProcess 信号、协议帧的解析与应答都在这里串行执行；
  帧经 queued 信号从读线程投递进来，顺序与到达序一致。
- 读线程（_FrameReader）：只做 stdin read1 + FrameDecoder.feed，按帧 emit；
  EOF → eof 信号，帧层违约 → violation 信号。QSocketNotifier 对 Windows
  匿名管道不可靠（Qt 文档对管道/字符设备的明示限制），所以帧读留在线程里。
- 心跳线程：与读循环无关，管道死亡时自行退出；写侧统一走 _Connection 的
  全局写锁，跨线程写帧互斥串行。

大帧背压：在飞帧上限 = 客户端流水线深度（预算门 §7 按用户动作计量），
服务端不额外缓冲整个字节流。
"""

import errno
import json
import os
import sys
import threading
import time

from PySide6.QtCore import QCoreApplication, QObject, QTimer, Qt, Signal

from voicepack_service.diagnostic import diagnostic
from voicepack_service.ipc_framing import (
    PROTOCOL_VERSION,
    EnvelopeError,
    FrameDecoder,
    FrameError,
    build_event,
    build_rep_err,
    build_rep_ok,
    validate_envelope,
)

SERVICE_NAME = "vocalis-service/0.2"
HEARTBEAT_INTERVAL_S = 5.0

_READER_CHUNK = 65536


class _ServiceState:
    def __init__(self):
        self.lock = threading.Lock()
        self.stop_heartbeat = threading.Event()
        self.frames_rx = 0
        self.frames_tx = 0
        self.greeted = False
        self.start_monotonic = time.monotonic()
        self.exit_code = None  # None=继续服务；int=已决定退出码，主循环将结束
        self.shutdown_requested = False
        self.shutdown_token = ""
        self.shutdown_check = None
        self.shutdown_check_scheduled = False
        self.shutdown_wake_signals = set()
        self.project_ops = None  # 懒加载：M1 project.* op，见 project_ops.py
        self.recent_completion_ops = None
        self.project_audio_settings_ops = None
        self.training_ops = None  # 懒加载：M2 train.*/task.* op，见 training_ops.py
        self.flow_ops = None  # 懒加载：M5.3 flow.* op（四阶段工作台），见 flow_ops.py
        self.annotation_review_ops = None
        self.reference_asr_ops = None
        self.land_ops = None  # 懒加载：M6 land.* op（陆战逐槽工作台），见 land_ops.py
        self.air_ops = None  # The same air authority, projected by current language.
        self.air_audio_ops = None
        self.production_batch = None
        self.audio_ops = None  # 懒加载：M3 audio.* op，见 audio_ops.py
        self.desk_media = None
        self.desk_speech = None
        self.settings_ops = None  # 懒加载：M4 settings.* op，见 settings_ops.py
        self.default_fmod_project = ""
        self.component_ops = None
        self.local_gsv_ops = None
        self.asr_models_ops = None
        self.pack_ops = None  # 懒加载：M4 B5 pack.* op，见 pack_ops.py
        self.author_ops = None  # 懒加载：M4 B6 author.* op，见 author_ops.py
        self.tools_ops = None  # 懒加载：tools.* op（工具枢纽六个面板），见 tools_ops.py


def _log(msg):
    sys.stderr.write("[service] %s\n" % msg)
    sys.stderr.flush()


class _FrameLog:
    """调试期 ASCII 行镜像（协议 §1），VOCALIS_IPC_LOG 显式开启，默认关。"""

    def __init__(self):
        path = os.environ.get("VOCALIS_IPC_LOG", "")
        self._fh = open(path, "a", encoding="utf-8", errors="replace") if path else None
        self.enabled = self._fh is not None

    def write(self, direction, envelope, raw_len):
        if self._fh is None:
            return
        # Both the live translation stream and material drafts may contain private text.
        op = envelope.get("op", "")
        if isinstance(op, str) and op.startswith(("audio_desk.speech.", "desk.media.")):
            envelope = {"kind": envelope.get("kind"), "id": envelope.get("id"), "op": op}
        preview = json.dumps(envelope, ensure_ascii=False)[:120]
        self._fh.write("%s %s id=%s bytes=%d %s\n"
                       % (direction, envelope.get("kind"), envelope.get("id"), raw_len, preview))
        self._fh.flush()


class _Connection:
    """stdout 帧写出（全局写锁，主线程与心跳线程共用）+ 计数。"""

    def __init__(self, state, frame_log, out, notify_disconnect):
        self._state = state
        self._frame_log = frame_log
        self._out = out
        self._notify_disconnect = notify_disconnect
        self.disconnected = False

    def _peer_gone(self, error):
        if isinstance(error, BrokenPipeError) or getattr(error, "winerror", None) in (109, 232, 233):
            return True
        if os.name != "nt" or error.errno != errno.EINVAL:
            return False
        # The Windows CRT can translate ERROR_NO_DATA into EINVAL. A native
        # zero-byte write to the same pipe distinguishes this from other EINVALs.
        import _winapi
        import msvcrt
        try:
            handle = msvcrt.get_osfhandle(self._out.fileno())
            if _winapi.GetFileType(handle) == _winapi.FILE_TYPE_PIPE:
                _winapi.WriteFile(handle, b"")
        except OSError as probe:
            return getattr(probe, "winerror", None) in (109, 232, 233)
        return False

    def _disconnect_locked(self, reason):
        if not self.disconnected:
            self.disconnected = True
            self._state.stop_heartbeat.set()
            self._notify_disconnect(reason)

    def input_closed(self):
        with self._state.lock:
            self._disconnect_locked("stdin EOF")

    def send(self, envelope):
        from voicepack_service.ipc_framing import encode_frame

        with self._state.lock:
            if not self.disconnected:
                raw = encode_frame(envelope)
                try:
                    self._out.write(raw)
                    self._out.flush()
                except OSError as error:
                    if not self._peer_gone(error):
                        raise
                    self._disconnect_locked(f"stdout: {error!r}")
                else:
                    self._state.frames_tx += 1
                    self._frame_log.write("tx", envelope, len(raw))
        diagnostic.sent(envelope, self._state.training_ops)
        if (envelope.get("kind") == "event" and envelope.get("op") != "service.heartbeat"
                and self._state.shutdown_check is not None):
            _schedule_shutdown_check(self._state)


class _FrameSink(QObject):
    """主线程帧消费：读线程经 queued 信号投递，事件队列保序。"""

    frames = Signal(list)
    input_eof = Signal()
    input_violation = Signal(str)
    peer_disconnected = Signal(str)


class _FrameReader(threading.Thread):
    """stdin 帧读线程：read1 + feed，出帧即 emit。

    QSocketNotifier 在 Windows 匿名管道上不可靠（Qt 文档对管道/字符设备的
    限制），帧读必须留在阻塞读的线程里；本线程不做任何解析与应答。
    """

    def __init__(self, stream, decoder, sink, stopped):
        super().__init__(name="ipc-frame-reader", daemon=True)
        self._stream = stream
        self._decoder = decoder
        self._sink = sink
        self._stopped = stopped

    def run(self):
        try:
            while not self._stopped.is_set():
                # read1（而非 read）：管道上有多少处理多少。read(n) 会凑满 n 字节
                # 才返回，大帧尾部的零头会让读循环卡死（已由跨进程钉复现）。
                chunk = self._stream.read1(_READER_CHUNK)
                if not chunk:
                    if not self._stopped.is_set():
                        self._sink.input_eof.emit()
                    return
                payloads = self._decoder.feed(chunk)
                if payloads and not self._stopped.is_set():
                    self._sink.frames.emit(payloads)
        except FrameError as exc:
            if not self._stopped.is_set():
                self._sink.input_violation.emit(str(exc))
        except (OSError, ValueError):
            # stdin 被关闭/失效：按 EOF 收档（干净退出），与旧阻塞循环一致。
            if not self._stopped.is_set():
                self._sink.input_eof.emit()


def _dispatch(conn, state, frame_log, envelope, finish):
    """处理一帧合法信封。返回 True 表示服务应立即停止处理后续帧。

    终局一律经 finish(退出码)（置 state.exit_code + quit 事件循环），
    不在槽里抛 SystemExit——PySide 槽内异常不会变成进程退出码。
    """
    kind = envelope["kind"]
    op = envelope["op"]
    payload = envelope["payload"]

    if kind != "req":
        # 协议 §4：方向违约走 protocol_error，服务不倒。
        conn.send(build_event("service.protocol_error",
                              {"code": "bad_envelope",
                               "params": {"detail": "service only accepts req, got %s" % kind}}))
        return False

    if not state.greeted:
        if op != "app.hello":
            conn.send(build_rep_err(envelope, "hello_required", {"got": op}))
            return False
        state.greeted = True

    if op == "app.hello":
        if payload.get("proto") != PROTOCOL_VERSION:
            conn.send(build_rep_err(envelope, "proto_mismatch",
                                    {"got": payload.get("proto"), "want": PROTOCOL_VERSION}))
            _log("proto mismatch (got %r), exiting 2" % (payload.get("proto"),))
            finish(2)
            return True
        conn.send(build_rep_ok(envelope, {"proto": PROTOCOL_VERSION,
                                          "service": SERVICE_NAME,
                                          "pid": os.getpid()}))
        return False

    if op == "app.ping":
        conn.send(build_rep_ok(envelope, {"seq": payload.get("seq")}))
        return False

    if op == "app.echo":
        conn.send(build_rep_ok(envelope, payload))
        return False

    if op == "test.timer":
        # 仅测试（事件循环 spike 钉）：主线程 QTimer 回调里应答。
        # QTimer 不触发 = 服务主线程没有活的事件循环，rep 永不到达。
        delay = min(max(int(payload.get("delay_ms", 0)), 0), 60000)
        QTimer.singleShot(delay, lambda: conn.send(build_rep_ok(envelope, {"fired": True})))
        return False

    if op == "test.qprocess":
        # 仅测试（事件循环 spike 钉）：QProcess finished 信号在主线程派发后应答，
        # 与 TaskManager 启动 worker.py 的机制同源。
        _spawn_probe_process(conn, envelope, payload)
        return False

    if op == "test.hang":
        # 仅测试：延迟应答，供 kill9 场景构造确定性的「在飞未决」状态。
        delay = min(max(float(payload.get("sleep_s", 0)), 0), 60.0)
        timer = threading.Timer(delay, lambda: conn.send(build_rep_ok(envelope, {"slept": True})))
        timer.daemon = True
        timer.start()
        return False

    if op == "app.shutdown":
        token = payload.get("token", "")
        if payload.get("prepare") is True:
            if not isinstance(token, str) or not token or state.shutdown_requested:
                conn.send(build_rep_err(envelope, "bad_params", {"field": "token"}))
                return False
            conn.send(build_rep_ok(envelope, {"accepted": True}))
            _prepare_shutdown(conn, state, token)
            return False
        if token and state.shutdown_token != token:
            conn.send(build_rep_err(envelope, "bad_params", {"field": "token"}))
            return False
        conn.send(build_rep_ok(envelope, {"accepted": True}))
        _begin_shutdown(conn, state, finish)
        return False

    if op == "app.shutdown.cancel":
        matched = bool(state.shutdown_token and state.shutdown_token == payload.get("token")
                       and not state.shutdown_requested)
        if matched:
            state.shutdown_token = ""
            state.shutdown_check = None
        conn.send(build_rep_ok(envelope, {"cancelled": matched}))
        return False

    if op == "app.shutdown.status":
        phase = "releasing" if state.shutdown_requested else "waiting" if state.shutdown_token else "idle"
        reason = _shutdown_wait_reason(state) if phase != "idle" else ""
        conn.send(build_rep_ok(envelope, {"phase": phase, "reason": reason or phase}))
        _schedule_shutdown_check(state)
        return False

    if (state.shutdown_requested or state.shutdown_token) and op in {
            "flow.infer.start", "flow.infer.prewarm", "land.audio.generate", "air.audio.generate", "project.remove",
            "land.batch.start", "air.batch.start", "land.batch.adopt", "air.batch.adopt", "air.production_batch.start",
            "land.audio.edit", "air.audio.edit", "land.export.start", "air.export.start"}:
        conn.send(build_rep_err(envelope, "application_exiting", {}))
        return False

    if op.startswith(("desk.media.", "audio_desk.speech.")):
        if (state.shutdown_requested or state.shutdown_token) and not op.endswith((".cancel", ".deactivate")):
            conn.send(build_rep_err(envelope, "application_exiting", {}))
            return False
        _dispatch_audio_desk(conn, state, envelope)
        return False

    if op.startswith("project."):
        return _dispatch_project(conn, state, envelope) is True

    if op.startswith("train.") or op.startswith("task."):
        return _dispatch_train(conn, state, envelope) is True

    if op.startswith("flow."):
        return _dispatch_flow(conn, state, envelope) is True

    if op.startswith("audio."):
        return _dispatch_audio(conn, state, envelope) is True

    if op.startswith(("land.batch.", "air.batch.")):
        return _dispatch_production_batch(conn, state, envelope)

    if op.startswith("land."):
        return _dispatch_land(conn, state, envelope) is True

    if op.startswith("air."):
        return _dispatch_air(conn, state, envelope) is True

    if op.startswith("settings."):
        return _dispatch_settings(conn, state, envelope) is True

    if op.startswith("pack."):
        return _dispatch_pack(conn, state, envelope) is True

    if op.startswith("author."):
        return _dispatch_author(conn, state, envelope) is True

    if op.startswith("components."):
        return _dispatch_components(conn, state, envelope) is True

    if op.startswith("tools."):
        return _dispatch_tools(conn, state, envelope) is True

    conn.send(build_rep_err(envelope, "unknown_op", {"op": op}))
    return False


_qprocess_keepalive: list = []


def _spawn_probe_process(conn, envelope, payload):
    """test.qprocess：起一个最小子进程，finished 信号回主线程后应答。

    timeout_ms 内未结束也显式应答（fail 而不是挂死），供反向验证用。
    """
    from PySide6.QtCore import QProcess

    timeout_ms = min(max(int(payload.get("timeout_ms", 10000)), 1), 60000)
    proc = QProcess()
    _qprocess_keepalive.append(proc)
    state = {"done": False}

    def _reply(payload_body):
        if state["done"]:
            return
        state["done"] = True
        conn.send(build_rep_ok(envelope, payload_body))

    def _on_finished(code, _status):
        out = bytes(proc.readAllStandardOutput()).decode("utf-8", "replace").strip()
        proc.deleteLater()
        if proc in _qprocess_keepalive:
            _qprocess_keepalive.remove(proc)
        _reply({"exit_code": int(code), "output": out})

    proc.finished.connect(_on_finished)
    proc.errorOccurred.connect(
        lambda error: _reply({"exit_code": -1, "output": "", "error": str(error)}))
    proc.start(sys.executable, ["-I", "-c", "print('pong')"])
    QTimer.singleShot(timeout_ms, lambda: _reply({"exit_code": -1, "output": "",
                                                  "error": "timeout"}))


def _training_ops(state, conn=None):
    """懒建 TrainingOps，并复用同一个 ProjectOps（共享「最近打开」会话）。

    conn 提供时把协议 event 发送器绑给 ops（task.changed / task.log /
    train.check.partial / train.check.done），幂等可重复绑定。
    """
    from voicepack_service.training_ops import TrainingOps

    if state.training_ops is None:
        state.training_ops = TrainingOps(project_ops=_project_ops(state))
    if conn is not None:
        state.training_ops.bind_events(
            lambda op, payload: conn.send(build_event(op, payload)))
    return state.training_ops


def _project_ops(state):
    from voicepack_service.project_ops import ProjectOps

    if state.project_ops is None:
        state.project_ops = ProjectOps()
        state.project_ops.bind_location_hook(lambda path, config: _rebind_project_location(state, path, config))
    return state.project_ops


def _recent_completion_ops(state, conn):
    from voicepack_service.recent_completion_ops import RecentCompletionOps

    if state.recent_completion_ops is None:
        state.recent_completion_ops = RecentCompletionOps(_project_ops(state))
    state.recent_completion_ops.bind_events(lambda op, payload: conn.send(build_event(op, payload)))
    return state.recent_completion_ops


def _rebind_project_location(state, path, config):
    """The original explicit-location busy/rebind gate; never creates a manager."""
    from pathlib import Path
    from voicepack_service.project_ops import ProjectOpsError

    target = Path(path).resolve()
    project_id = config["project_id"]
    project = state.project_ops
    old_locations = {Path(old).resolve() for old in project.store.locations_for_id(project_id)
                     if Path(old).resolve() != target}
    training = state.training_ops
    manager = getattr(training, "_task_manager", None)
    if manager is not None:
        old_locations.update(record.request.project_path.resolve() for record in manager.records()
            if record.request.project_id == project_id and record.request.project_path.resolve() != target)
    if not old_locations:
        return
    # Existing processing/export jobs remain owned by their original paths.
    # Do not instantiate coordinators, load models or stop a running task here.
    for owner in (state.land_ops, state.air_audio_ops):
        coordinator = getattr(owner, "_coordinator", None)
        if coordinator is not None and any(coordinator.has_project_work(old)
                                           for old in old_locations | {target}):
            raise ProjectOpsError("project_busy", {"detail": "Finish audio work before selecting another project location."})
    for owner in (state.pack_ops, state.author_ops):
        session = getattr(owner, "session", None)
        if session and Path(session["path"]).resolve() in old_locations | {target} and getattr(owner, "_jobs", None):
            raise ProjectOpsError("project_busy", {"detail": "Finish the current project operation before selecting another location."})
    manual = getattr(state.tools_ops, "_manual_ops", None)
    if manual is not None and any(Path(job["project"]).resolve() in old_locations | {target}
                                  for job in manual._jobs.values()):
        raise ProjectOpsError("project_busy", {"detail": "Finish manual audio preparation before selecting another location."})
    if config.get("workflow", "gsv") == "tools" or manager is None:
        return
    if any(manager.has_active(old) for old in old_locations | {target}):
        raise ProjectOpsError("project_busy", {"detail": "Finish model tasks before selecting another project location."})
    try:
        for old in sorted(old_locations, key=str):
            manager.rebind_project_location(old, target, project_id)
    except (OSError, ValueError, RuntimeError) as exc:
        raise ProjectOpsError("project_busy", {"detail": str(exc)}) from exc


def _audio_ops(state):
    """懒建 AudioOps，复用同一个 ProjectOps（共享「最近打开」会话与校验）。"""
    from voicepack_service.audio_ops import AudioOps

    if state.audio_ops is None:
        state.audio_ops = AudioOps(project_ops=_project_ops(state))
    return state.audio_ops


def _flow_ops(state, conn=None):
    """懒建 FlowOps（四阶段工作台），会话与事件共用 TrainingOps。"""
    from voicepack_service.flow_ops import FlowOps

    training = _training_ops(state, conn)
    if getattr(state, "flow_ops", None) is None:
        state.flow_ops = FlowOps(training)
    return state.flow_ops


def _land_ops(state, conn=None):
    """懒建 LandOps（M6 land.* op，陆战逐槽工作台）。

    会话与事件共用 TrainingOps：land.* 读的是当前已打开项目的权威记录，切换项目
    时必须与四阶段工作台看到同一份会话，否则两个页面会各自认一份 revision。
    """
    from voicepack_service.land_ops import LandOps

    project = _project_ops(state)
    if getattr(state, "land_ops", None) is None:
        settings = _settings_ops(state).store
        state.land_ops = LandOps(project_ops=project, preset_root=settings.directory,
                                settings_store=settings)
    opened = project.opened or {}
    config = opened.get("config") or {}
    if config.get("workflow", "gsv") != "tools":
        # Only actual model production needs a training/model session. Tools
        # keep their own stable audio owner and never initialize a train draft.
        state.land_ops.train = _training_ops(state, conn)
        state.land_ops.flow = _flow_ops(state, conn)
    else:
        state.land_ops.train = None
        state.land_ops.flow = None
    if conn is not None:
        # 音频准备完成事件（land.audio.changed）需要往当前连接写帧。
        state.land_ops.bind_events(lambda op, payload: conn.send(build_event(op, payload)))
    return state.land_ops


def _air_ops(state):
    from voicepack_service.air_ops import AirOps

    if getattr(state, "air_ops", None) is None:
        state.air_ops = AirOps(_project_ops(state), preset_root=_settings_ops(state).store.directory)
    # Text/table reads do not construct a model or training session. An already
    # existing selection is projected only if AirOps verifies its ownership.
    state.air_ops.train = state.training_ops
    return state.air_ops


def _air_audio_ops(state, conn):
    from voicepack_service.air_audio_ops import AirAudioOps

    text_ops = _air_ops(state)
    if state.air_audio_ops is None:
        state.air_audio_ops = AirAudioOps(text_ops, audio_backend=_land_ops(state, conn))
    else:
        _land_ops(state, conn)  # update the shared execution owner's current workflow
    state.air_audio_ops.bind_events(lambda op, payload: conn.send(build_event(op, payload)))
    return state.air_audio_ops


def _dispatch_track_io(conn, state, envelope, handler):
    def finished(result, error):
        try:
            conn.send(build_rep_err(envelope, error.code, error.params) if error else build_rep_ok(envelope, result))
        finally:
            _schedule_shutdown_check(state)
    handler(envelope["payload"], reply=finished)


def _dispatch_audio_desk(conn, state, envelope):
    from pathlib import Path
    from voicepack_service.desk_media_ops import DeskMediaOps
    from voicepack_service.project_ops import ProjectOpsError

    op, payload = envelope["op"], envelope["payload"]
    try:
        if op == "desk.media.deactivate":
            result = (state.desk_media.deactivate(payload) if state.desk_media is not None
                      else {"deactivated": False})
            speech = state.desk_speech
            if (speech is not None and speech.running()
                    and speech.context.get("project_id") == payload.get("project_id")
                    and payload.get("project_path")
                    and Path(speech.context["project_path"]) == Path(payload["project_path"])):
                speech.cancel_all()
            conn.send(build_rep_ok(envelope, result))
            return
        if state.desk_media is None:
            state.desk_media = DeskMediaOps(_project_ops(state))
        if op.startswith("audio_desk.speech."):
            from voicepack_service.desk_speech_ops import DeskSpeechOps
            if state.desk_speech is None:
                def publish(name, data):
                    conn.send(build_event(name, data))
                    _schedule_shutdown_check(state)
                state.desk_speech = DeskSpeechOps(lambda: _flow_ops(state, conn), state.desk_media, publish)
            conn.send(build_rep_ok(envelope, state.desk_speech.dispatch(op, payload)))
            return
        check = state.desk_media.capture(payload)
        owner = _land_ops(state, conn)

        project = Path(payload["project_path"])
        land_update = {}

        def land_changed(target, candidate_id, *, revision=None):
            if revision is not None:
                # Stale confirmation before registration: no audio changed.
                land_update.update(revision=revision, item_id=target["item_id"],
                                   language=target["language"], material_id=payload["material_id"])
                return
            # Runs on the existing media worker, after publish or rollback, never on the IPC thread.
            from voicepack_service.land_ops import _land_audio_update
            land_update.update(_land_audio_update(project, target["item_id"], candidate_id),
                               item_id=target["item_id"], language=target["language"],
                               material_id=payload["material_id"], targeted_land_update=True)

        def present(result, error):
            if op not in ("desk.media.overwrite", "desk.media.commit"):
                return
            current = _project_ops(state).opened or {}
            if current.get("path") != project or current.get("config", {}).get("project_id") != payload["project_id"]:
                return
            if error and not land_update:
                # A rejected desk candidate may have advanced the air revision.
                # Invalidate only the confirmed slot. The selected view reads
                # its current revision via audio.get, never orders hash tokens.
                target = payload.get("target" if op == "desk.media.commit" else "expected_source") or {}
                if (isinstance(target, dict) and target.get("category") == "air"
                        and target.get("project_id") == payload["project_id"] and target.get("item_id")
                        and target.get("language") and payload.get("material_id")
                        and current.get("config", {}).get("category") == "air"):
                    conn.send(build_event("air.audio.changed", {
                        "project_id": payload["project_id"], "project_path": str(project),
                        "item_id": target["item_id"], "language": target["language"],
                        "material_id": payload["material_id"], "state": "error", "has_track": False}))
                return
            if land_update and not land_update.get("targeted_land_update"):
                conn.send(build_event("land.revision.changed", {
                    **land_update, "project_id": payload["project_id"], "project_path": str(project)}))
                return
            category = "land" if land_update else result["category"]
            change = land_update or result
            ready = not land_update or "item" in land_update
            if ready:
                reader = _air_audio_ops(state, conn) if category == "air" else owner
                reader._request_audio_states(project, [change["item_id"]], change["language"])
            conn.send(build_event(category + ".audio.changed", {
                **change, "state": "ready" if ready else "error", "has_track": ready,
                "audio_id": (change.get("item") or change).get("audio_id", ""),
                "project_id": payload["project_id"], "project_path": str(project)}))

        def start(args, reply):
            def finished(result, error):
                try:
                    present(result, error)
                finally:
                    reply(result, error)

            def work():
                try:
                    return state.desk_media.run(op, args, check=check, land_changed=land_changed)
                except Exception:
                    # A pre-publication refusal can also race a commit to a
                    # different slot. Synchronize the lease, never claim audio.
                    target = args.get("target" if op == "desk.media.commit" else "expected_source") or {}
                    if (not land_update and op in ("desk.media.commit", "desk.media.overwrite")
                            and isinstance(target, dict) and target.get("category") == "land"
                            and target.get("project_id") == args["project_id"]):
                        from voicepack_backend import audio_state, land_voicepack
                        try:
                            check()
                            if audio_state.enabled(project):
                                revision = audio_state.read_index(project, "land", keys={})["revision"]
                            else:
                                revision = land_voicepack.load_land_store_raw(project)["revision"]
                            land_changed(target, None, revision=revision)
                        except (KeyError, OSError, ValueError):
                            # A closed project or unreadable store cannot supply a
                            # revision. Preserve the original operation error.
                            pass
                    raise

            owner._queue_audio_io(work, lambda result: result, finished, "audio_desk_error")
        _dispatch_track_io(conn, state, envelope, start)
    except ProjectOpsError as exc:
        conn.send(build_rep_err(envelope, exc.code, exc.params))
    except (ValueError, OSError, RuntimeError) as exc:
        conn.send(build_rep_err(envelope, "audio_desk_error", {"detail": str(exc)}))


def _dispatch_row_thumbnails(conn, envelope, ops):
    def finished(rows, error):
        code = "air_store_unreadable" if envelope["op"].startswith("air.") else "land_store_unreadable"
        conn.send(build_rep_err(envelope, code, {"detail": error})
                  if error else build_rep_ok(envelope, {"rows": rows}))
    ops.thumbnails(envelope["payload"], finished)


def _dispatch_air(conn, state, envelope):
    from voicepack_service.project_ops import ProjectOpsError

    op, payload = envelope["op"], envelope["payload"]
    try:
        if op in ("air.audio.import", "air.audio.edit", "air.export.start", "air.export.preview"):
            ops = _air_audio_ops(state, conn)
            handler = {"air.audio.import": ops.audio_import, "air.audio.edit": ops.audio_edit,
                       "air.export.start": ops.export_start,
                       "air.export.preview": ops.export_preview}[op]
            return _dispatch_track_io(conn, state, envelope, handler)
        if op == "air.audio.thumbnails":
            return _dispatch_row_thumbnails(conn, envelope, _air_audio_ops(state, conn))
        if op.startswith("air.production_batch.") or op in ("air.audio.get", "air.audio.generate", "air.audio.retry",
                  "air.export.cancel",
                  "air.completion.start", "air.completion.select", "air.completion.stop"):
            result = _air_audio_ops(state, conn).handle(op, payload)
        else:
            result = _air_ops(state).handle(op, payload)
        conn.send(build_rep_ok(envelope, result))
    except ProjectOpsError as exc:
        conn.send(build_rep_err(envelope, exc.code, exc.params))
    except Exception as exc:
        _log("%s failed: %r" % (op, exc))
        conn.send(build_rep_err(envelope, "internal_error", {"op": op}))
    return None


def _dispatch_production_batch(conn, state, envelope):
    from voicepack_service.production_batch import ProductionBatchOps
    from voicepack_service.project_ops import ProjectOpsError

    op, payload = envelope["op"], envelope["payload"]
    scope, _, action = op.split(".", 2)
    if action not in ("start", "cancel", "adopt"):
        conn.send(build_rep_err(envelope, "unknown_op", {"op": op}))
        return False
    try:
        batch = state.production_batch
        if action == "start":
            ops = _land_ops(state, conn) if scope == "land" else _air_audio_ops(state, conn)
            opened = state.project_ops.opened or {}
            config = opened.get("config") or {}
            if config.get("category") != scope or config.get("project_id") != payload.get("project_id"):
                raise ProjectOpsError("session_required", {})
            if batch is None:
                batch = state.production_batch = ProductionBatchOps(
                    _training_ops(state, conn).task_manager,
                    lambda event_op, data: conn.send(build_event(event_op, data)),
                )
            result = ops.audio_generate(payload, batch=batch)
        elif action == "cancel":
            result = batch.cancel(scope, payload) if batch else {}
        else:
            if batch is None:
                raise ProjectOpsError("session_required", {})
            result = batch.adopt(scope, payload)
        conn.send(build_rep_ok(envelope, result))
    except ProjectOpsError as exc:
        conn.send(build_rep_err(envelope, exc.code, exc.params))
    except Exception as exc:
        _log("%s failed: %r" % (op, exc))
        conn.send(build_rep_err(envelope, "internal_error", {"op": op}))
    return False


def _settings_ops(state):
    """懒建 SettingsOps（M4 settings.* op）。

    AppSettingsStore 在实例里只建一次：CAS 基线 _snapshot 挂在实例上，逐请求
    新建会让冲突判定漂移。legacy AppData 目录在构造前解析——先设应用身份
    （与 main.py:17-18 启动 GUI 时一致），QStandardPaths 才能落到
    .../AppData/Roaming/voicewt/战争雷霆语音包制作软件；身份设置只在本函数做，
    不进模块 import 期。
    """
    from voicepack_service.settings_ops import SettingsOps

    if state.settings_ops is None:
        # 隔离测试钩子（docs/ipc_protocol.md §6）：测试设置该环境变量时把设置存储
        # 定向到指定目录且不做 legacy AppData 兼容读取；生产不得设置。
        redirect = os.environ.get("VOCALIS_SETTINGS_DIR")
        if redirect:
            from pathlib import Path

            state.settings_ops = SettingsOps(data_dir=Path(redirect), legacy_directory=None)
            return state.settings_ops
        from PySide6.QtCore import QStandardPaths

        QCoreApplication.setOrganizationName("voicewt")
        QCoreApplication.setApplicationName("战争雷霆语音包制作软件")
        legacy = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
        state.settings_ops = SettingsOps(legacy_directory=legacy or None)
    return state.settings_ops


def _dispatch_settings(conn, state, envelope):
    """settings.* op（M4）：settings.get / settings.save.profile / settings.save.general。"""
    from voicepack_service.project_ops import ProjectOpsError

    op = envelope["op"]
    payload = envelope["payload"]
    changed_fields = set()
    handlers = {
        "settings.get": lambda: _settings_ops(state).get(),
        "settings.save.profile": lambda: _settings_ops(state).save_profile(payload),
        "settings.save.general": lambda: _settings_ops(state).save_general(payload, changed_fields=changed_fields),
        "settings.save.training_presets": lambda: _settings_ops(state).save_training_presets(payload),
        "settings.regeneration.get": lambda: _settings_ops(state).regeneration_preferences(),
        "settings.regeneration.acknowledge": lambda: _settings_ops(state).acknowledge_regeneration_warning(),
        "settings.production_random.get": lambda: _settings_ops(state).production_random_preferences(),
        "settings.production_random.save": lambda: _settings_ops(state).save_production_random(payload),
    }
    handler = handlers.get(op)
    if handler is None:
        conn.send(build_rep_err(envelope, "unknown_op", {"op": op}))
        return None
    try:
        result = handler()
        conn.send(build_rep_ok(envelope, result))
    except ProjectOpsError as exc:
        conn.send(build_rep_err(envelope, exc.code, exc.params))
    except Exception as exc:  # handler 未捕获异常：服务不倒（协议 §6 internal_error）
        _log("%s failed: %r" % (op, exc))
        conn.send(build_rep_err(envelope, "internal_error", {"op": op}))
    else:
        if changed_fields and state.pack_ops is not None:
            state.pack_ops.settings_saved(changed_fields, result["general"])
        if op in ("settings.get", "settings.save.general"):
            project = result["general"]["fmod_project"]
            if project != state.default_fmod_project:
                state.default_fmod_project = project
                if project:
                    _warm_fmod_default(conn, state, project, "fmod_project" in changed_fields)
    return None


def _warm_fmod_default(conn, state, project, changed):
    from PySide6.QtCore import QThreadPool

    def probe():
        def cancelled():
            return state.stop_heartbeat.is_set() or state.default_fmod_project != project

        def ready():
            conn.send(build_event("pack.fmod.default", {"project": project}))

        try:
            from voicepack_backend.fmod_event_index import warm_project
            warm_project(project, cancelled, ready=ready, force=changed)
        except InterruptedError:
            pass
        except Exception as exc:
            _log(f"FMOD 默认工程索引未完成：{exc}")

    QThreadPool.globalInstance().start(probe)


def _pack_ops(state, conn=None):
    """懒建 PackOps，并复用同一个 ProjectOps（共享「最近打开」会话与校验）。

    conn 提供时把协议 event 发送器绑给 ops（pack.state / pack.job / pack.log），
    幂等可重复绑定（与 training_ops 同口径）。
    """
    from voicepack_service.pack_ops import PackOps

    if state.pack_ops is None:
        state.pack_ops = PackOps(project_ops=_project_ops(state))
    if conn is not None:
        state.pack_ops.bind_events(lambda op, payload: conn.send(build_event(op, payload)))
    return state.pack_ops


def _dispatch_pack(conn, state, envelope):
    """pack.* op（M4 B5）：校对打包会话 / 核对 / FMOD 关联 / 同步 / 构建。

    业务判定全在后端（packaging_jobs + fmod），本层只做参数透传与错误码映射；
    长任务立刻回 `{job_id,operation}`，生命周期经 `pack.job` 事件推送。
    """
    from voicepack_service.project_ops import ProjectOpsError

    op = envelope["op"]
    payload = envelope["payload"]
    ops = _pack_ops(state, conn)
    handlers = {
        "pack.session.open": lambda: ops.open_session(payload.get("path", ""),
            project_id=payload.get("project_id"), language=payload.get("language")),
        "pack.state": lambda: ops.snapshot(returning=payload.get("returning") is True),
        "pack.audit": lambda: ops.audit(),
        "pack.audit.rows": lambda: ops.audit_rows(payload),
        "pack.fmod.inspect": lambda: ops.inspect(),
        "pack.gain.save": lambda: ops.save_group_gain(payload),
        "pack.association.save": lambda: ops.save_association(
            payload.get("fmod_project", ""), payload.get("platform", ""),
            payload.get("expected_revision")),
        "pack.sync.preview": lambda: ops.sync_preview(),
        "pack.sync.apply": lambda: ops.sync_apply(payload.get("expected_mapping_signature")),
        "pack.build.start": lambda: ops.build(payload.get("rwr_beep_mode", "stock"),
            land_replace_prompt=payload.get("land_replace_prompt", False)),
        "pack.build.cancel": lambda: ops.build_cancel(),
        "pack.fmod.confirm_missing": lambda: ops.confirm_missing(payload.get("job_id"), payload.get("choice")),
        "pack.debug.open": lambda: ops.debug_open(),
        "pack.distribution.preview": lambda: ops.distribution_preview(),
        "pack.distribution.details": lambda: ops.distribution_details(payload),
        "pack.distribution.apply": lambda: ops.distribution_apply(
            payload.get("expected_input_signature")),
        "pack.external.preview": lambda: ops.external_preview(payload),
        "pack.external.apply": lambda: ops.external_apply(payload.get("expected_signature"),
            confirmed=payload.get("confirmed", False), payload=payload),
    }
    handler = handlers.get(op)
    if handler is None:
        conn.send(build_rep_err(envelope, "unknown_op", {"op": op}))
        return None
    try:
        if (ops.session and ops.session["category"] == "air" and op in (
                "pack.distribution.preview", "pack.distribution.apply",
                "pack.sync.preview", "pack.sync.apply", "pack.build.start")):
            ops._require_context(payload)
        conn.send(build_rep_ok(envelope, handler()))
    except ProjectOpsError as exc:
        conn.send(build_rep_err(envelope, exc.code, exc.params))
    except Exception as exc:  # handler 未捕获异常：服务不倒（协议 §6 internal_error）
        _log("%s failed: %r" % (op, exc))
        conn.send(build_rep_err(envelope, "internal_error", {"op": op}))
    return None


def _author_ops(state, conn=None):
    """懒建 AuthorOps，复用同一个 ProjectOps（共享「最近打开」会话与校验）。

    conn 提供时把协议 event 发送器绑给 ops（author.job / author.log），幂等。
    """
    from voicepack_service.author_ops import AuthorOps

    if state.author_ops is None:
        state.author_ops = AuthorOps(project_ops=_project_ops(state))
    if conn is not None:
        state.author_ops.bind_events(lambda op, payload: conn.send(build_event(op, payload)))
    return state.author_ops


def _dispatch_author(conn, state, envelope):
    """author.* op（M4 B6）：AimerWT 作品适配（资料/媒体/兼容检查/发布）。

    业务判定全在 AuthorAdaptationStore / run_author_adaptation_job；本层只透传与
    错误码映射。load/profile/草稿是同步 op（毫秒级）；preview/save/check/build
    走作业池，立刻回 `{job_id,operation}`，结果经 `author.job` 事件推送。
    """
    from voicepack_service.project_ops import ProjectOpsError

    op = envelope["op"]
    payload = envelope["payload"]
    ops = _author_ops(state, conn)
    revision = payload.get("expected_revision")
    handlers = {
        "author.session.open": lambda: ops.open_session(payload.get("path", "")),
        "author.load": lambda: ops.load(),
        "author.profile": lambda: ops.profile(),
        "author.preview": lambda: ops.preview(payload.get("info") or {},
                                              payload.get("media_inputs") or {}),
        "author.save": lambda: ops.save(payload.get("info") or {},
                                        payload.get("media_inputs") or {}, revision),
        "author.draft.save": lambda: ops.draft_save(payload.get("info") or {},
                                                    payload.get("media_inputs") or {},
                                                    revision),
        "author.draft.discard": lambda: ops.draft_discard(revision),
        "author.check": lambda: ops.check(payload.get("bank_files") or [],
                                          payload.get("output_path", ""),
                                          payload.get("mode", "full"),
                                          bool(payload.get("info_bank")),
                                          bool(payload.get("cover_bank"))),
        "author.build": lambda: ops.build(payload.get("plan") or {},
                                          bool(payload.get("overwrite_confirmed"))),
        "author.cancel": lambda: ops.cancel(),
    }
    handler = handlers.get(op)
    if handler is None:
        conn.send(build_rep_err(envelope, "unknown_op", {"op": op}))
        return None
    try:
        conn.send(build_rep_ok(envelope, handler()))
    except ProjectOpsError as exc:
        conn.send(build_rep_err(envelope, exc.code, exc.params))
    except Exception as exc:  # handler 未捕获异常：服务不倒（协议 §6 internal_error）
        _log("%s failed: %r" % (op, exc))
        conn.send(build_rep_err(envelope, "internal_error", {"op": op}))
    return None


def _dispatch_audio(conn, state, envelope):
    """audio.* op（M3）：audio.session.open / audio.waveform。"""
    from voicepack_service.project_ops import ProjectOpsError

    op = envelope["op"]
    payload = envelope["payload"]
    handlers = {
        "audio.session.open": lambda: _audio_ops(state).open_session(
            payload.get("path", ""), payload.get("language") or None),
        "audio.waveform": lambda: _audio_ops(state).waveform(
            str(payload.get("item_id", "")),
            payload.get("bins", 1024)),
    }
    handler = handlers.get(op)
    if handler is None:
        conn.send(build_rep_err(envelope, "unknown_op", {"op": op}))
        return None
    try:
        conn.send(build_rep_ok(envelope, handler()))
    except ProjectOpsError as exc:
        conn.send(build_rep_err(envelope, exc.code, exc.params))
    except Exception as exc:  # handler 未捕获异常：服务不倒（协议 §6 internal_error）
        _log("%s failed: %r" % (op, exc))
        conn.send(build_rep_err(envelope, "internal_error", {"op": op}))
    return None


def _dispatch_land(conn, state, envelope):
    """land.* op（M6）：陆战逐槽台词、台词表往返与逐槽音频动作。"""
    from voicepack_service.project_ops import ProjectOpsError

    op = envelope["op"]
    payload = envelope["payload"]
    ops = _land_ops(state, conn)
    handlers = {
        "land.store.get": lambda: ops.store_get(payload),
        "land.scope.set": lambda: ops.scope_set(payload),
        "land.store.ensure": lambda: ops.store_ensure(payload),
        "land.lyrics.preview": lambda: ops.lyrics_preview(payload),
        "land.lyrics.presets": lambda: ops.lyrics_presets(payload),
        "land.lyrics.adopt": lambda: ops.lyrics_adopt(payload),
        "land.lyrics.export": lambda: ops.lyrics_export(payload),
        "land.lyrics.selection.list": lambda: ops.lyrics_selection(payload, "list"),
        "land.lyrics.selection.preview": lambda: ops.lyrics_selection(payload, "preview"),
        "land.lyrics.selection.open": lambda: ops.lyrics_selection(payload, "open"),
        "land.lyrics.selection.restore": lambda: ops.lyrics_selection(payload, "restore"),
        "land.lyrics.selection.enter": lambda: ops.lyrics_selection(payload, "enter"),
        "land.audio.get": lambda: ops.audio_get(payload),
        "land.audio.import": lambda: ops.audio_import(payload),
        "land.audio.silence": lambda: ops.audio_silence(payload),
        "land.audio.undo": lambda: ops.audio_undo(payload),
        "land.allocation.preview": lambda: ops.allocation_preview(payload),
        "land.allocation.apply": lambda: ops.allocation_apply(payload),
        "land.audio.generate": lambda: ops.audio_generate(payload),
        "land.audio.retry": lambda: ops.audio_retry(payload),
        "land.completion.start": lambda: ops.completion_start(payload),
        "land.completion.select": lambda: ops.completion_select(payload),
        "land.completion.stop": lambda: ops.completion_stop(payload),
        "land.export.cancel": lambda: ops.export_cancel(payload),
    }
    handler = handlers.get(op)
    track_io = {"land.text.set": ops.text_set, "land.audio.copy": ops.audio_copy,
                "land.audio.edit": ops.audio_edit, "land.audio.silence": ops.audio_silence,
                "land.audio.undo": ops.audio_undo, "land.export.start": ops.export_start,
                "land.export.preview": ops.export_preview,
                "land.audio.sync_artillery_coordinates": ops.sync_artillery_coordinates,
                "land.audio.sync_crew_tracks": ops.sync_crew_tracks}
    if handler is None and op not in track_io and op != "land.audio.thumbnails":
        conn.send(build_rep_err(envelope, "unknown_op", {"op": op}))
        return None
    try:
        if "project_id" in payload:
            opened = ops.project_ops.opened or {}
            if payload["project_id"] != (opened.get("config") or {}).get("project_id"):
                raise ProjectOpsError("project_invalid", {"detail": "陆战请求与当前项目不一致"})
        if op in track_io:
            return _dispatch_track_io(conn, state, envelope, track_io[op])
        if op == "land.audio.thumbnails":
            return _dispatch_row_thumbnails(conn, envelope, ops)
        if op == "land.allocation.apply":
            return _dispatch_track_io(conn, state, envelope, ops.allocation_fill)
        conn.send(build_rep_ok(envelope, handler()))
    except ProjectOpsError as exc:
        conn.send(build_rep_err(envelope, exc.code, exc.params))
    except Exception as exc:  # handler 未捕获异常：服务不倒（协议 §6 internal_error）
        _log("%s failed: %r" % (op, exc))
        conn.send(build_rep_err(envelope, "internal_error", {"op": op}))
    return None


def _dispatch_train(conn, state, envelope):
    """train.* / task.* op：docs/frontend_m2_training.md §4 + 协议 §6（第二步交互）。"""
    from voicepack_service.project_ops import ProjectOpsError

    op = envelope["op"]
    payload = envelope["payload"]
    from voicepack_backend.training_drafts import DraftError
    from voicepack_backend.app_settings import AppSettingsError

    ops = lambda: _training_ops(state, conn)

    def retention_finished(result, error):
        conn.send(build_rep_err(envelope, error.code, error.params) if error else build_rep_ok(envelope, result))

    def retry_task():
        training = ops()
        result = training.task_retry(str(payload.get("task_id", "")), bool(payload.get("confirm_fp16")))
        # A retry after a restart may be the first production action. Reconnect
        # the frozen slot's existing handler before the queued worker starts.
        request = training.task_manager.get(result["task_id"]).request
        if request.kind == "inference":
            if request.parameters.get("air_context"):
                _air_audio_ops(state, conn)._adoption_instance()
            elif request.parameters.get("land_context"):
                _land_ops(state, conn)._adoption_instance()
        return result

    handlers = {
        "train.session.set_project": lambda: ops().set_project(
            payload.get("path", ""), payload.get("speaker_id") or None),
        "train.session.select_speaker": lambda: ops().select_speaker(
            str(payload.get("speaker_id", ""))),
        "train.snapshot": lambda: ops().snapshot(),
        "train.draft.get": lambda: ops().draft_get(),
        "train.draft.save": lambda: ops().draft_save(payload),
        "train.annotation.editing": lambda: ops().annotation_editing(payload),
        "train.check.start": lambda: ops().check_start(
            payload.get("version") or None, payload.get("dataset_id") or None),
        "train.check.status": lambda: ops().check_status(),
        "train.device.inventory": lambda: ops().device_inventory(payload.get("inventory")),
        "train.device.refresh": lambda: ops().device_refresh(
            payload.get("version") or None, bool(payload.get("force", True))),
        "task.list": lambda: ops().task_list(),
        "task.detail": lambda: ops().task_detail(str(payload.get("task_id", ""))),
        "task.submit": lambda: ops().task_submit(
            str(payload.get("kind", "")), payload.get("version") or None,
            payload.get("dataset_id") or None, bool(payload.get("confirm_fp16"))),
        "task.cancel": lambda: ops().task_cancel(str(payload.get("task_id", ""))),
        "task.retry": retry_task,
        "task.reverify": lambda: ops().task_reverify(str(payload.get("task_id", ""))),
        "task.resume": lambda: ops().task_resume(
            str(payload.get("task_id", "")),
            int(payload["epochs"]) if payload.get("epochs") is not None else None),
        "task.loss.get": lambda: ops().loss_get(str(payload.get("task_id", "")), payload.get("cursor")),
        "task.weights.get": lambda: ops().weights_get(str(payload.get("task_id", ""))),
        "task.weights.retain": lambda: ops().weights_retain(str(payload.get("task_id", "")), payload.get("keep_ids"),
                                                         payload.get("confirm_permanent_delete") is True,
                                                         finished=retention_finished),
    }
    handler = handlers.get(op)
    if handler is None:
        conn.send(build_rep_err(envelope, "unknown_op", {"op": op}))
        return None
    try:
        if op in ("train.check.start", "task.submit"):
            ops().require_model_context(payload)
        result = handler()
        if op != "task.weights.retain" or result is not None:
            conn.send(build_rep_ok(envelope, result))
    except (ProjectOpsError, DraftError) as exc:
        # The first speaker snapshot may need the user's default training preset.
        if isinstance(exc.__cause__, AppSettingsError):
            error = _settings_ops(state)._map_error(op, exc.__cause__)
        elif isinstance(exc, DraftError):
            error = ProjectOpsError("draft_invalid", {"detail": str(exc)})
        else:
            error = exc
        conn.send(build_rep_err(envelope, error.code, error.params))
    except Exception as exc:  # handler 未捕获异常：服务不倒（协议 §6 internal_error）
        _log("%s failed: %r" % (op, exc))
        conn.send(build_rep_err(envelope, "internal_error", {"op": op}))
    return None


def _annotation_review_ops(state, conn):
    from voicepack_service.annotation_review_ops import AnnotationReviewOps

    if state.annotation_review_ops is None:
        state.annotation_review_ops = AnnotationReviewOps(_flow_ops(state, conn))
    state.annotation_review_ops.bind_events(lambda op, payload: conn.send(build_event(op, payload)))
    return state.annotation_review_ops


def _reference_asr_ops(state, conn):
    from voicepack_service.reference_asr_ops import ReferenceAsrOps

    if state.reference_asr_ops is None:
        state.reference_asr_ops = ReferenceAsrOps(_flow_ops(state, conn))
    return state.reference_asr_ops


def _dispatch_flow(conn, state, envelope):
    """flow.* op（M5.3）：四阶段工作台（标注/ASR/数据集/推理）。

    会话复用 `TrainingOps`（同一项目/说话人/版本）；写路径全部经后端既有
    AnnotationStore / TaskManager，客户端不拼冻结值。
    """
    from voicepack_service.project_ops import ProjectOpsError

    op = envelope["op"]
    payload = envelope["payload"]
    ops = lambda: _flow_ops(state, conn)
    handlers = {
        "flow.reference_asr.options": lambda: _reference_asr_ops(state, conn).options(payload),
        "flow.reference_asr.precheck": lambda: _reference_asr_ops(state, conn).precheck(payload),
        "flow.reference_asr.start": lambda: _reference_asr_ops(state, conn).start(payload),
        "flow.reference_asr.cancel": lambda: _reference_asr_ops(state, conn).cancel(payload),
        "flow.reference_asr.accept": lambda: _reference_asr_ops(state, conn).accept(payload),
        "flow.annotation.get": lambda: ops().annotation_get(summary_only=payload.get("summary_only") is True),
        "flow.annotation.editor.open": lambda: _annotation_review_ops(state, conn).open(payload),
        "flow.annotation.editor.page": lambda: _annotation_review_ops(state, conn).page(payload),
        "flow.annotation.editor.save": lambda: _annotation_review_ops(state, conn).save(payload),
        "flow.annotation.editor.export": lambda: _annotation_review_ops(state, conn).export(payload),
        "flow.annotation.editor.waveform": lambda: _annotation_review_ops(state, conn).waveform(payload),
        "flow.annotation.editor.candidates": lambda: _annotation_review_ops(state, conn).candidates(payload),
        "flow.annotation.editor.adopt": lambda: _annotation_review_ops(state, conn).adopt(payload),
        "flow.annotation.waveform": lambda: ops().annotation_waveform(
            str(payload.get("item_id", "")), payload.get("bins", 1024)),
        "flow.annotation.review": lambda: ops().annotation_review(
            str(payload.get("item_id", "")),
            payload.get("text") if payload.get("text") is not None else None,
            payload.get("reviewed") if payload.get("reviewed") is not None else None),
        "flow.annotation.import": lambda: ops().annotation_import(payload),
        "flow.annotation.export": lambda: ops().annotation_export(payload),
        "flow.annotation.candidates": lambda: ops().annotation_candidates(),
        "flow.annotation.adopt": lambda: ops().annotation_adopt(payload),
        "flow.cards.list": lambda: ops().cards_list(payload),
        "flow.cards.get": lambda: ops().cards_get(payload),
        "flow.cards.inspect": lambda: ops().cards_inspect(payload),
        "flow.cards.inspect.cancel": lambda: ops().cards_inspect_cancel(),
        "flow.cards.save": lambda: ops().cards_save(payload),
        "flow.cards.remove": lambda: ops().cards_remove(payload),
        "flow.synthesis.get": lambda: ops().synthesis_get(),
        "flow.synthesis.save": lambda: ops().synthesis_save(payload),
        "flow.asr.models.get": lambda: ops().asr_models_get(),
        "flow.asr.models.save": lambda: ops().asr_models_save(payload),
        "flow.asr.settings.get": lambda: ops().asr_settings_get(),
        "flow.asr.settings.save": lambda: ops().asr_settings_save(payload),
        "flow.asr.start": lambda: ops().asr_start(payload),
        "flow.asr.cancel": lambda: ops().asr_cancel(),
        "flow.dataset.inspect": lambda: ops().dataset_inspect(),
        "flow.infer.history": lambda: ops().infer_history(),
        "flow.infer.options": lambda: ops().infer_options(),
        "flow.models.select": lambda: ops().models_select(payload),
        "flow.models.external": lambda: ops().models_external_get(),
        "flow.models.external.save": lambda: ops().models_external_update(payload),
        "flow.models.external.restore": lambda: ops().models_external_update(payload, restore=True),
        "flow.infer.start": lambda: ops().infer_start(payload),
        "flow.infer.session": lambda: ops().infer_session(),
        "flow.infer.prewarm": lambda: ops().infer_prewarm(payload),
        "flow.infer.release": lambda: ops().infer_release(),
        "flow.infer.visible": lambda: ops().infer_visible(payload),
        "flow.export.start": lambda: ops().export_start(payload),
        "flow.export.cancel": lambda: ops().export_cancel(),
    }
    if op == "flow.models.external.inspect":
        try:
            ops().models_external_inspect(payload, lambda result: conn.send(build_rep_ok(envelope, result)))
        except ProjectOpsError as exc:
            conn.send(build_rep_err(envelope, exc.code, exc.params))
        return None
    handler = handlers.get(op)
    if handler is None:
        conn.send(build_rep_err(envelope, "unknown_op", {"op": op}))
        return None
    try:
        conn.send(build_rep_ok(envelope, handler()))
    except ProjectOpsError as exc:
        conn.send(build_rep_err(envelope, exc.code, exc.params))
    except Exception as exc:  # handler 未捕获异常：服务不倒（协议 §6 internal_error）
        _log("%s failed: %r" % (op, exc))
        conn.send(build_rep_err(envelope, "internal_error", {"op": op}))
    return None


def _component_ops(state, conn):
    from voicepack_service.component_ops import ComponentOps

    if state.component_ops is None:
        state.component_ops = ComponentOps(project_ops=_project_ops(state),
            inventory_provider=lambda: getattr(state.training_ops, "_device_inventory", None),
            in_use_provider=lambda: _component_in_use(state),
            local_sources_provider=lambda: _local_gsv_ops(state, conn).state())
    state.component_ops.bind_events(lambda op, payload: conn.send(build_event(op, payload)))
    return state.component_ops


def _component_in_use(state):
    # Same metadata projection as the native components page; no probes/imports.
    used = []
    manager = getattr(state.training_ops, "_task_manager", None)
    if manager is not None and manager.has_active():
        used.append("vocalis.gsv")
        if any(str(getattr(record.request.kind, "value", record.request.kind)) == "asr"
               and str(getattr(record.status, "value", record.status)) in
               {"queued", "preflighting", "running", "cancelling"} for record in manager.records()):
            used.append("vocalis.asr")
    manual = getattr(state.tools_ops, "_manual_ops", None)
    if any(getattr(getattr(owner, "_coordinator", None), "pending", None)
           for owner in (state.land_ops, state.air_audio_ops, manual)):
        used.append("vocalis.ffmpeg")
    return used


def _dispatch_components(conn, state, envelope):
    """组件概览和显式本地 GSV 来源配置。"""
    from voicepack_service.project_ops import ProjectOpsError

    op = envelope["op"]
    payload = envelope["payload"]
    if op == "components.asr.models.capabilities":
        from PySide6.QtCore import QThreadPool
        from voicepack_backend.asr_runtime_selection import model_device_options

        def probe():
            try:
                report = model_device_options(payload.get("model_id"), payload.get("gpu_index", 0))
                reply = build_rep_ok(envelope, report)
            except Exception as exc:
                reply = build_rep_err(envelope, "asr_runtime_unavailable", {"detail": str(exc)})
            conn.send(reply)

        QThreadPool.globalInstance().start(probe)
        return None
    ops = lambda: _component_ops(state, conn)
    local = lambda: _local_gsv_ops(state, conn)
    asr = lambda: _asr_models_ops(state, conn)

    def detect_gsv():
        if state.asr_models_ops is not None and state.asr_models_ops.running():
            raise ProjectOpsError("service_busy", {"detail": "正在补齐 ASR 模型，请等待或取消本次下载。"})
        return local().detect(payload)

    def inspect_asr():
        profile = local().state()["families"]["legacy"].get("active") or {}
        if payload.get("whisper_cache") is True:
            return asr().link_gsv_cache(profile, payload.get("request_id"))
        return asr().inspect(profile) if profile.get("root") else asr().state()

    def asr_models_state():
        profile = local().state()["families"]["legacy"].get("active") or {}
        return asr().inspect(profile, force=False) if profile.get("root") else asr().state()

    def download_asr():
        if state.local_gsv_ops is not None and state.local_gsv_ops.running():
            raise ProjectOpsError("service_busy", {"detail": "正在切换本地 GPT-SoVITS 来源，请在完成后重新确认下载。"})
        return asr().download(payload)

    handlers = {
        "components.overview": lambda: ops().overview(),
        "components.projects": lambda: ops().projects(),
        "components.usage.start": lambda: ops().usage_start(payload),
        "components.usage.cancel": lambda: ops().usage_cancel(payload),
        "components.usage.state": lambda: ops().usage_state(),
        "components.gsv.state": lambda: local().state(),
        "components.gsv.candidate": lambda: local().save_candidate(payload),
        "components.gsv.detect": detect_gsv,
        "components.gsv.cancel": lambda: local().cancel(),
        "components.asr.models.state": asr_models_state,
        "components.asr.models.select": lambda: asr().select(payload),
        "components.asr.models.inspect": inspect_asr,
        "components.asr.models.cache": lambda: asr().cache(payload),
        "components.asr.models.import": lambda: asr().import_model(payload),
        "components.asr.models.download_plan": lambda: asr().download_plan(payload),
        "components.asr.models.download": download_asr,
        "components.asr.models.cancel": lambda: asr().cancel_all(),
    }
    handler = handlers.get(op)
    if handler is None:
        conn.send(build_rep_err(envelope, "unknown_op", {"op": op}))
        return None
    try:
        conn.send(build_rep_ok(envelope, handler()))
    except ProjectOpsError as exc:
        conn.send(build_rep_err(envelope, exc.code, exc.params))
    except (OSError, ValueError, RuntimeError) as exc:
        conn.send(build_rep_err(envelope, "components_overview_failed", {"detail": str(exc)}))
    except Exception as exc:  # handler 未捕获异常：服务不倒（协议 §6 internal_error）
        _log("%s failed: %r" % (op, exc))
        conn.send(build_rep_err(envelope, "internal_error", {"op": op}))
    return None


def _local_gsv_ops(state, conn):
    from voicepack_service.local_gsv_ops import LocalGsvOps

    def clear_device_cache():
        training = state.training_ops
        if training is not None:
            training.cancel_probe()
            training._device_inventory = {}
            if training._probe is not None:
                training._probe.cache_clear()

    def register_asr_models(profile):
        from voicepack_service.project_ops import ProjectOpsError

        try:
            _asr_models_ops(state, conn).inspect(profile)
        except ProjectOpsError as exc:
            conn.send(build_event("components.asr.models.changed",
                                  {"phase": "failed", "detail": exc.params.get("detail", str(exc))}))
        except (OSError, ValueError, RuntimeError) as exc:
            conn.send(build_event("components.asr.models.changed", {"phase": "failed", "detail": str(exc)}))

    if state.local_gsv_ops is None:
        state.local_gsv_ops = LocalGsvOps(
            lambda: getattr(state.training_ops, "_task_manager", None),
            lambda op, payload: conn.send(build_event(op, payload)),
            clear_device_cache,
            lambda: _schedule_shutdown_check(state),
            register_asr_models,
        )
    return state.local_gsv_ops


def _asr_models_ops(state, conn):
    from voicepack_service.asr_models_ops import AsrModelsOps

    if state.asr_models_ops is None:
        state.asr_models_ops = AsrModelsOps(
            lambda op, payload: conn.send(build_event(op, payload)),
            on_settled=lambda: _schedule_shutdown_check(state))
    return state.asr_models_ops


def _tools_ops(state, conn=None):
    """懒建 ToolsOps（工具枢纽六个面板），复用同一 ProjectOps 的「已打开项目」。"""
    from voicepack_service.tools_ops import ToolsOps

    if state.tools_ops is None:
        state.tools_ops = ToolsOps(project_ops=_project_ops(state),
                                   busy_check=lambda: _service_busy(state),
                                   migration_guard=lambda source: _guard_project_migration(state, source),
                                   migration_commit=lambda result: _commit_project_migration(state, result))
    if conn is not None:
        def send(op, payload):
            if (op == "tools.patch.state" and payload.get("operation") == "publish"
                    and payload.get("phase") == "done" and state.pack_ops is not None):
                session = state.pack_ops.session
                if session and session["project_id"] == payload["result"]["work_id"]:
                    session["update_published"] = True
            conn.send(build_event(op, payload))
            if (op == "tools.installer.state" and payload.get("operation") == "asr_runtime"
                    and payload.get("phase") == "done" and payload.get("returncode") == 0):
                conn.send(build_event("components.asr.models.changed",
                                      {**_asr_models_ops(state, conn).state(), "phase": "installed"}))
            if (op == "tools.manual.prepared" and payload.get("scope") == "air" and payload.get("track_id")
                    and state.air_audio_ops is not None):
                state.air_audio_ops.manual_prepared(payload)
        state.tools_ops.bind_events(send)
    return state.tools_ops


def _guard_project_migration(state, source):
    """Inspect held project work and release idle inference; never create it."""
    from pathlib import Path
    from voicepack_service.project_ops import ProjectOpsError

    roots = {Path(source).resolve()}
    opened = getattr(state.project_ops, "opened", None)
    if opened and opened.get("path"):
        roots.add(Path(opened["path"]).resolve())

    def busy(detail):
        raise ProjectOpsError("project_busy", {"detail": detail})

    for owner, field in ((state.project_ops, "_lyrics_runner"),
                         (state.annotation_review_ops, "_runner"),
                         (state.flow_ops, "_cards_inspection")):
        runner = getattr(owner, field, None)
        if runner is not None and runner.running():
            busy("Wait for the current project read/write operation to finish before migration.")
    if state.reference_asr_ops is not None and state.reference_asr_ops.running():
        busy("Finish reference transcription before migration.")
    for owner in (state.land_ops, state.air_audio_ops):
        context = getattr(owner, "_completion_context", None)
        if context and Path(context["project_path"]).resolve() in roots:
            owner._completion_stop()
        if getattr(owner, "_completion_jobs", None):
            busy("Wait for the audio observer to finish stopping before migration.")
        coordinator = getattr(owner, "_coordinator", None)
        if coordinator is not None and any(coordinator.has_project_work(root) for root in roots):
            busy("Finish audio preparation and export before migration.")
    for owner in (state.pack_ops, state.author_ops):
        session = getattr(owner, "session", None)
        if session and Path(session["path"]).resolve() in roots and getattr(owner, "_jobs", None):
            busy("Finish the current packaging operation before migration.")
    manual = getattr(state.tools_ops, "_manual_ops", None)
    if manual is not None and any(Path(job["project"]).resolve() in roots for job in manual._jobs.values()):
        busy("Finish manual audio preparation before migration.")
    manager = getattr(state.training_ops, "_task_manager", None)
    if manager is not None:
        if any(manager.has_active(root) for root in roots):
            busy("Finish or cancel the current model tasks before migration.")
        pending = getattr(getattr(manager, "_resident", None), "pending_warm", None)
        if manager.has_live_session() or pending is not None:
            manager.release_inference_session()
            if manager.has_live_session():
                busy("The inference session is stopping. Wait for it to exit, then retry migration.")


def _commit_project_migration(state, result):
    """Commit only this published source/target pair, in the original order."""
    from pathlib import Path
    from voicepack_backend.project_migration import mark_migration_indexed

    source, target = Path(result["source"]).resolve(), Path(result["destination"]).resolve()
    identity = result["project_id"]
    project = state.project_ops
    config = project.store.load_project(target)
    if config.get("project_id") != identity:
        raise ValueError("The published project identity does not match the migration result.")
    from voicepack_backend import audio_state_migration
    audio_state_migration.ensure(target)
    manager = getattr(state.training_ops, "_task_manager", None)
    if manager is not None:
        manager.rebind_project_location(source, target, identity)
    config = project.store.relocated(source, target, identity)
    if not result.get("rollback"):
        mark_migration_indexed(result)
    project.opened = {"path": target, "config": config}
    return {"path": str(target), "config": config}


def _schedule_shutdown_check(state):
    if state.shutdown_check is None or state.shutdown_check_scheduled:
        return
    state.shutdown_check_scheduled = True

    def check_current():
        state.shutdown_check_scheduled = False
        if state.shutdown_check is not None:
            state.shutdown_check()

    QTimer.singleShot(0, QCoreApplication.instance(), check_current)


def _watch_shutdown_work(state, check):
    state.shutdown_check = check
    # A finished task in another project need not emit a visible task.changed.
    for owner, name in ((getattr(state.training_ops, "_task_manager", None), "idle"),
                        (state.production_batch, "settled"),
                        (getattr(state.air_audio_ops, "production_batch", None), "settled"),
                        (getattr(state.land_ops, "_adoption", None), "settled"),
                        (getattr(state.air_audio_ops, "_adoption", None), "settled")):
        signal = getattr(owner, name, None)
        if signal is not None and signal not in state.shutdown_wake_signals:
            signal.connect(lambda: _schedule_shutdown_check(state))
            state.shutdown_wake_signals.add(signal)
    _schedule_shutdown_check(state)


def _shutdown_wait_reason(state):
    if state.desk_speech is not None and state.desk_speech.running():
        return "asr" if state.desk_speech.context.get("action") == "asr" else "other"
    if getattr(state.project_ops, "removing", False):
        return "removal"
    manager = getattr(state.training_ops, "_task_manager", None)
    if manager is not None:
        from voicepack_backend.gsv_task_contract import ACTIVE_STATUSES, TaskKind
        for record in manager.records():
            if record.status in ACTIVE_STATUSES:
                return {TaskKind.INFERENCE: "generation", TaskKind.ASR: "asr"}.get(
                    record.request.kind, "training")
    if state.production_batch is not None and state.production_batch.pending:
        return "generation"
    air_batch = getattr(state.air_audio_ops, "production_batch", None)
    if air_batch is not None and air_batch.pending:
        return "generation"
    for ops in (state.land_ops, state.air_audio_ops, state.flow_ops):
        if getattr(ops, "_audio_io_replies", None):
            return "saving"
        adoption = getattr(ops, "_adoption", None)
        if adoption is not None and adoption.pending:
            return "saving"
        coordinator = getattr(ops, "_coordinator", None)
        if coordinator is not None and coordinator.pending:
            return "saving"
    if getattr(state.flow_ops, "_export_job", None) is not None:
        return "saving"
    if (getattr(state.flow_ops, "_asr_job", None) is not None
            or (state.reference_asr_ops is not None and state.reference_asr_ops.running())):
        return "asr"
    if any(ops is not None and ops.running()
           for ops in (state.local_gsv_ops, state.asr_models_ops)):
        return "other"
    if (getattr(state.author_ops, "_jobs", None) or getattr(state.tools_ops, "_job", None)
            or _service_busy(state, include_model_work=False)):
        return "other"
    return ""


def _prepare_shutdown(conn, state, token):
    state.shutdown_token = token
    last_reason = None

    def update():
        nonlocal last_reason
        reason = _shutdown_wait_reason(state)
        if reason == last_reason:
            return
        last_reason = reason
        if reason:
            conn.send(build_event("service.shutdown.waiting", {"token": token, "reason": reason}))
        else:
            conn.send(build_event("service.shutdown.prepared", {"token": token}))

    _watch_shutdown_work(state, update)


def _begin_shutdown(conn, state, finish):
    if state.shutdown_requested:
        return
    state.shutdown_requested = True
    state.shutdown_token = ""
    manager = getattr(state.training_ops, "_task_manager", None)

    def advance():
        if state.shutdown_check is None:
            return
        try:
            if _shutdown_wait_reason(state):
                return
            if manager is not None and not manager.shutdown_complete():
                return
        except (OSError, RuntimeError) as exc:
            state.shutdown_check = None
            state.shutdown_requested = False
            if conn.disconnected:
                _log(f"service cleanup failed: {exc}")
                finish(1)
                return
            conn.send(build_event("service.shutdown.failed", {"detail": str(exc)}))
            return
        state.shutdown_check = None
        conn.send(build_event("service.shutdown.ready", {"released": True}))
        conn.send(build_event("service.bye", {"frames_rx": state.frames_rx,
                                              "frames_tx": state.frames_tx}))
        finish(0)

    _watch_shutdown_work(state, advance)
    if manager is not None:
        # EOF 即前端已走，先把训练/推理侧的优雅释放发出去，再等关闭原因清空。顺序不能反：
        # 释放发不出去，活跃记录会把原因永远钉在 training/generation，进程收不掉。
        manager.shutdown()
    if state.local_gsv_ops is not None:
        state.local_gsv_ops.cancel()
    if state.asr_models_ops is not None:
        state.asr_models_ops.cancel_all()
    if getattr(state.flow_ops, "_asr_job", None) is not None:
        state.flow_ops.asr_cancel()
    if state.reference_asr_ops is not None:
        state.reference_asr_ops.cancel_all()
    if state.desk_speech is not None:
        state.desk_speech.cancel_all()
    if state.production_batch is not None:
        state.production_batch.shutdown()
    air_batch = getattr(state.air_audio_ops, "production_batch", None)
    if air_batch is not None:
        air_batch.stop()


def _service_busy(state, *, include_model_work=True) -> bool:
    """工具包写操作的忙门：同一进程里还有确定的活没跑完就不许动组件树。

    判定口径（任一为真即忙）：
    1) 打包作业在跑；
    2) 手动调整作业在跑；
    3) 工具域作业在跑（安装器子进程 / 裁剪作业 / 工具包自身作业）；
    4) 设备探测进程在跑；
    5) 任务管理器有活动作业，或推理会话还有排队的预热请求。
    查询异常按「忙」处理——宁可不写组件。唯一例外是任务管理器根本取不到
    （服务进程是 QCoreApplication 且禁 QtWidgets，取不到＝这个进程没有模型任务），
    那种情况不能当成忙，否则工具包写入会被永久锁死。
    """
    try:
        batch = getattr(state, "production_batch", None)
        if batch is not None and batch.pending:
            return True
        air_batch = getattr(getattr(state, "air_audio_ops", None), "production_batch", None)
        if air_batch is not None and air_batch.pending:
            return True
        project = getattr(state, "project_ops", None)
        runner = getattr(project, "_lyrics_runner", None)
        if runner is not None and runner.running():
            return True
        pack = getattr(state, "pack_ops", None)
        if pack is not None and getattr(pack, "_jobs", None):
            return True

        review = getattr(state, "annotation_review_ops", None)
        review_runner = getattr(review, "_runner", None)
        if review_runner is not None and review_runner.running():
            return True
        inspection = getattr(getattr(state, "flow_ops", None), "_cards_inspection", None)
        if inspection is not None and inspection.running():
            return True

        tools = getattr(state, "tools_ops", None)
        if tools is not None:
            manual = getattr(tools, "_manual_ops", None)
            if manual is not None and getattr(manual, "_jobs", None):
                return True
            installer = getattr(tools, "_installer_ops", None)
            if installer is not None and getattr(installer, "_job", None) is not None:
                return True
            for name in ("_clip_ops", "_packages_ops", "_patch_ops", "_video_ops"):
                ops = getattr(tools, name, None)
                runner = getattr(ops, "_runner", None)
                if runner is not None and runner.running():
                    return True

        training = getattr(state, "training_ops", None)
        if include_model_work and training is not None:
            probe = getattr(training, "_probe", None)
            if probe is not None and probe.isRunning():
                return True
            manager = getattr(training, "_task_manager", None)
            if manager is not None and _task_manager_busy(manager):
                return True
    except Exception:  # noqa: BLE001 - 查询失败按「忙」处理，宁可不写组件
        return True
    return False


def _task_manager_busy(manager) -> bool:
    """活动作业或排队中的预热请求都算忙；查询失败也算忙。"""
    try:
        if manager.has_active():
            return True
        resident = getattr(manager, "_resident", None)
        return resident is not None and getattr(resident, "pending_warm", None) is not None
    except Exception:  # noqa: BLE001
        return True


def _dispatch_tools(conn, state, envelope):
    """tools.* op：六个面板的只读投影 + 迁移向导作业（进度走 tools.migration.state）。"""
    from voicepack_service.project_ops import ProjectOpsError

    op = envelope["op"]
    payload = envelope["payload"]
    try:
        result = _tools_ops(state, conn).handle(op, payload)
        if result is None:
            conn.send(build_rep_err(envelope, "unknown_op", {"op": op}))
            return False
        conn.send(build_rep_ok(envelope, result))
    except ProjectOpsError as exc:
        conn.send(build_rep_err(envelope, exc.code, exc.params))
    except Exception as exc:  # handler 未捕获异常：服务不倒
        _log("%s failed: %r" % (op, exc))
        conn.send(build_rep_err(envelope, "internal_error", {"op": op}))
    return False


def _dispatch_project(conn, state, envelope):
    """project.* op（M1/M5-A）：最近列表、打开、新建、移入回收站、恢复、仅从列表移除。"""
    from voicepack_service.project_ops import ProjectOpsError

    op = envelope["op"]
    payload = envelope["payload"]
    try:
        ops = _project_ops(state)
        if op == "project.speaker_sources":
            conn.send(build_rep_ok(envelope, ops.speaker_sources()))
            return None
        if op == "project.speaker_source":
            result = ops.resolve_speaker_source(payload, use_copies=False)
            result.pop("pair", None)
            conn.send(build_rep_ok(envelope, result))
            return None
        if op == "project.tts.options":
            conn.send(build_rep_ok(envelope, ops.tts_options()))
            return None
        if op in ("project.tts.get", "project.tts.save"):
            result = _training_ops(state, conn).project_tts(payload, save=op.endswith(".save"))
            conn.send(build_rep_ok(envelope, result))
            return None
        if op in ("project.audio_settings.get", "project.audio_settings.save"):
            from voicepack_service.project_audio_settings_ops import ProjectAudioSettingsOps
            if state.project_audio_settings_ops is None:
                state.project_audio_settings_ops = ProjectAudioSettingsOps(ops)
            handler = (state.project_audio_settings_ops.get if op.endswith(".get")
                       else state.project_audio_settings_ops.save)
            conn.send(build_rep_ok(envelope, handler(payload)))
            return None
        if op == "project.recent.list":
            conn.send(build_rep_ok(envelope, ops.list_recent(payload.get("limit", 8))))
            return None
        if op == "project.recent.stages":
            conn.send(build_rep_ok(envelope, ops.recent_stages(payload)))
            return None
        if op in ("project.open", "project.relocate"):
            result = (ops.open(payload.get("path", ""), payload.get("confirmed_project_id", ""),
                               expected_workflow=payload.get("expected_workflow", ""))
                      if op == "project.open" else ops.relocate(payload))
            from voicepack_service.track_delivery_preparation import schedule
            if result["config"].get("workflow") == "tools":
                schedule(ops.opened["path"], result["config"]["category"])
                conn.send(build_rep_ok(envelope, result))
                return None
            try:
                training = state.training_ops
                manager = getattr(training, "_task_manager", None)
                from voicepack_backend.gsv_task_contract import ACTIVE_STATUSES
                active_training = next((record for record in manager.records()
                    if record.request.project_id == result["config"]["project_id"]
                    and record.request.project_path.resolve() == ops.opened["path"]
                    and record.status in ACTIVE_STATUSES and record.request.kind.value in ("sovits_train", "gpt_train")),
                    None) if manager is not None else None
                if active_training is not None:
                    result["resume_training_task_id"] = active_training.task_id
                    ops.opened["training_speaker_id"] = active_training.request.speaker_id
                speakers = [] if active_training is not None else ops.production_speakers()
                if speakers:
                    result["resume_speaker_id"] = _training_ops(state).restore_production(speakers)
            except (OSError, ValueError, TypeError, ProjectOpsError) as exc:
                # Damaged optional navigation evidence must not prevent opening the project.
                _log("production navigation unavailable: %r" % exc)
            # Navigation and delivery used to contend for the same project's source guard.
            schedule(ops.opened["path"], result["config"]["category"])
            conn.send(build_rep_ok(envelope, result))
            return None
        if op == "project.production.entered":
            conn.send(build_rep_ok(envelope, _training_ops(state).enter_production(payload)))
            return None
        if op == "project.workspace.canvas":
            # 只读画布投影：仅聚合当前已打开项目，不写项目；任何数据缺失都降级。
            from pathlib import Path

            from voicepack_backend.workspace_canvas import canvas_overview

            opened = ops.opened
            if opened is None:
                conn.send(build_rep_err(envelope, "project_not_open", {}))
                return None
            requested = str(payload.get("path") or "")
            if requested and Path(requested).resolve() != opened["path"]:
                conn.send(build_rep_err(envelope, "project_not_open", {}))
                return None
            manager = getattr(state.training_ops, "_task_manager", None)
            pack = state.pack_ops
            packaging = None
            if pack and pack.session and pack.session["path"] == opened["path"]:
                # 只读已有会话回执，不打开会话、重新核对或提交任务。
                packaging = dict(pack.session["config"], **pack._context(), path=str(opened["path"]),
                                 audit=pack._audit_projection(), job=pack._job_projection(),
                                 audit_items=pack._audit_raw.get("items", ()), last_build=pack._last_build)
            root = opened["path"]
            production_only = payload.get("production_only") is True
            records = tuple(manager.records()) if manager is not None and not production_only else ()
            generation = payload.get("generation")
            if not generation:
                conn.send(build_rep_ok(envelope, canvas_overview(root, packaging=packaging, records=records,
                                                                 production_only=production_only)))
                return None

            from PySide6.QtCore import QThreadPool

            def send_lanes(overview):
                conn.send(build_event("project.workspace.lanes", {
                    "path": requested, "generation": generation, "overview": overview}))

            def collect():
                try:
                    overview = canvas_overview(root, packaging=packaging, records=records,
                                               production_only=production_only, on_lanes=send_lanes if payload.get("initial") else None)
                    reply = build_rep_ok(envelope, overview)
                except Exception as exc:
                    _log("project.workspace.canvas failed: %r" % exc)
                    reply = build_rep_err(envelope, "internal", {"op": op})
                conn.send(reply)

            QThreadPool.globalInstance().start(collect)
            return None
        if op == "project.completion.watch":
            conn.send(build_rep_ok(envelope, _recent_completion_ops(state, conn).watch(payload)))
            return None
        if op == "project.completion.stop":
            conn.send(build_rep_ok(envelope, _recent_completion_ops(state, conn).stop(payload)))
            return None
        if op == "project.lyrics.import":
            ops.bind_lyrics_events(lambda event_op, event_payload:
                conn.send(build_event(event_op, event_payload)))
            conn.send(build_rep_ok(envelope, ops.start_lyrics_import(payload)))
            return None
        if op == "project.draft.validate_step":
            conn.send(build_rep_ok(envelope, ops.validate_draft_step(payload)))
            return None
        if op == "project.create":
            result = ops.create(payload)
            speaker = result.pop("reuse_ready_speaker_id", "")
            if speaker:
                try:
                    result["resume_speaker_id"] = _training_ops(state).restore_production([speaker])
                except (OSError, ValueError, TypeError, ProjectOpsError) as exc:
                    _log("production navigation unavailable: %r" % exc)
            conn.send(build_rep_ok(envelope, result))
            return None
        if op == "project.cover.set":
            conn.send(build_rep_ok(envelope, ops.set_cover(payload)))
            return None
        if op == "project.tools.rename":
            conn.send(build_rep_ok(envelope, ops.rename_tool_project(payload)))
            return None
        if op == "project.remove":
            def guard_removal(root):
                from pathlib import Path
                from voicepack_backend.gsv_task_contract import ACTIVE_STATUSES

                manager = getattr(state.training_ops, "_task_manager", None)
                for record in manager.records() if manager is not None else ():
                    if record.request.project_path == root and record.status in ACTIVE_STATUSES:
                        raise ProjectOpsError("project_busy", {"detail":
                            f"{record.request.kind} · {record.task_id} · {record.status}"})
                for owner in (state.air_audio_ops, state.land_ops):
                    coordinator = getattr(owner, "_coordinator", None)
                    if coordinator is not None and coordinator.has_project_work(root):
                        raise ProjectOpsError("project_busy", {"detail": "正在处理或导出该项目的音轨。"})
                for owner in (state.pack_ops, state.author_ops):
                    session = getattr(owner, "session", None)
                    jobs = getattr(owner, "_jobs", {})
                    if jobs and session and Path(session["path"]) == root:
                        job_id, job = next(iter(jobs.items()))
                        operation = job["operation"] if isinstance(job, dict) else job
                        raise ProjectOpsError("project_busy", {"detail": f"{operation} · {job_id}"})

            def removal_completed(result, error):
                try:
                    if error is None:
                        conn.send(build_rep_ok(envelope, result))
                    else:
                        conn.send(build_rep_err(envelope, error.code, error.params))
                finally:
                    _schedule_shutdown_check(state)

            ops.remove(payload, removal_completed, guard=guard_removal)
            return None
        if op == "project.restore":
            conn.send(build_rep_ok(envelope, ops.restore(payload)))
            return None
        if op == "project.recent.remove":
            conn.send(build_rep_ok(envelope, ops.forget_recent(payload)))
            return None
    except ProjectOpsError as exc:
        conn.send(build_rep_err(envelope, exc.code, exc.params))
        return None
    except Exception as exc:  # handler 未捕获异常：服务不倒（协议 §6 internal_error）
        _log("project op %r failed: %r" % (op, exc))
        conn.send(build_rep_err(envelope, "internal_error", {"op": op}))
        return None
    conn.send(build_rep_err(envelope, "unknown_op", {"op": op}))
    return None


def _ensure_app():
    """服务主线程的 QCoreApplication（QtCore only；禁 QtWidgets 是硬约束）。

    进程内复用单例：一次进程一个 Q*Application 族实例；serve() 在同进程内
    多次调用（隔离测试）时共用，不销毁重建——销毁后 reader 仍可能 emit。
    """
    app = QCoreApplication.instance()
    if app is None:
        app = QCoreApplication([])
    return app


def serve(stdin=None, stdout=None, project_ops=None, training_ops=None, audio_ops=None,
          settings_ops=None, pack_ops=None, author_ops=None):
    """服务主循环。stdin/stdout 参数仅测试注入用；生产用二进制模式的 0/1。

    返回退出码（0=干净 EOF；3=帧超限断连）；proto 不匹配以 SystemExit(2) 抛出
    （与 M0 契约一致，进程内钉依赖）。
    """
    if os.name == "nt":
        import msvcrt

        if stdin is None and stdout is None:
            msvcrt.setmode(0, os.O_BINARY)
            msvcrt.setmode(1, os.O_BINARY)

    state = _ServiceState()
    state.project_ops = project_ops
    if state.project_ops is None and training_ops is not None:
        # train.* 与 project.* 必须共用同一个 ProjectOps（共享「最近打开」会话）；
        # 测试只注入 training_ops 时若各建一套，project.open 会落到真实 user_data。
        state.project_ops = training_ops.project_ops
    if state.project_ops is None and audio_ops is not None:
        # 同一条纪律：audio.* 与 project.* 共用一套会话/校验。
        state.project_ops = audio_ops.project_ops
    if state.project_ops is None and pack_ops is not None:
        # pack.* 同理（校对打包与 project.open 共用同一次校验与最近索引会话）。
        state.project_ops = pack_ops.project_ops
    if state.project_ops is None and author_ops is not None:
        # author.* 同理。
        state.project_ops = author_ops.project_ops
    state.training_ops = training_ops
    state.audio_ops = audio_ops
    state.settings_ops = settings_ops
    state.pack_ops = pack_ops
    state.author_ops = author_ops
    app = _ensure_app()
    sink = _FrameSink()
    frame_log = _FrameLog()
    conn = _Connection(state, frame_log,
                       stdout if stdout is not None else sys.stdout.buffer,
                       sink.peer_disconnected.emit)

    def finish(code):
        """终局：置退出码并结束主线程事件循环（幂等）。"""
        if state.exit_code is None:
            state.exit_code = code
            state.stop_heartbeat.set()
            app.quit()

    def _heartbeat():
        while not state.stop_heartbeat.wait(HEARTBEAT_INTERVAL_S):
            try:
                conn.send(build_event("service.heartbeat", {
                    "uptime_s": round(time.monotonic() - state.start_monotonic, 3),
                    "frames_rx": state.frames_rx,
                    "frames_tx": state.frames_tx,
                }))
            except Exception as exc:  # 管道已死等；主循环会先感知 EOF。
                _log("heartbeat stopped: %r" % (exc,))
                return

    decoder = FrameDecoder()
    stopped = threading.Event()
    reader = _FrameReader(stdin if stdin is not None else sys.stdin.buffer,
                          decoder, sink, stopped)

    def _on_frames(payloads):
        try:
            for payload in payloads:
                if state.exit_code is not None or conn.disconnected:
                    return
                with state.lock:
                    state.frames_rx += 1
                try:
                    envelope = json.loads(payload.decode("utf-8"))
                except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                    # 协议 §4：坏 JSON/UTF-8 = protocol_error 后继续服务。
                    if frame_log.enabled:
                        frame_log.write("rx", {"kind": "<bad-json>", "id": "?"}, len(payload))
                    conn.send(build_event("service.protocol_error",
                                          {"code": "bad_json",
                                           "params": {"detail": str(exc)}}))
                    continue
                if frame_log.enabled:
                    frame_log.write("rx", envelope, len(payload))
                try:
                    validate_envelope(envelope)
                except EnvelopeError as exc:
                    conn.send(build_event("service.protocol_error",
                                          {"code": "bad_envelope",
                                           "params": {"field": exc.field, "detail": exc.detail}}))
                    continue
                diagnostic.request(envelope)
                outcome = _dispatch(conn, state, frame_log, envelope, finish)
                if outcome == "shutdown":
                    finish(0)
                    return
                if outcome is True:  # 终局（proto mismatch）：停止处理同批后续帧
                    return
        except Exception as exc:  # 协议 §3：其它退出码 = 异常
            _log("frame pump aborted: %r" % (exc,))
            finish(1)

    sink.frames.connect(_on_frames)

    def _on_disconnect(reason):
        if state.exit_code is not None:
            return
        try:
            _log(f"frontend IPC disconnected ({reason}); draining service")
            if state.recent_completion_ops is not None:
                state.recent_completion_ops.stop_all()
            if state.pack_ops is not None:
                # A package job may be waiting for a decision from the lost window.
                state.pack_ops.cancel_all()
        finally:
            _begin_shutdown(conn, state, finish)

    def _on_violation(detail):
        # 协议 §1/§4：帧超限 = 立即断连（尽力通知后退出码 3）。
        _log("frame violation: %s; exiting 3" % (detail,))
        try:
            conn.send(build_event("service.protocol_error",
                                  {"code": "frame_too_large",
                                   "params": {"detail": detail}}))
        except Exception:
            pass
        finish(3)

    sink.input_eof.connect(conn.input_closed, Qt.ConnectionType.QueuedConnection)
    sink.peer_disconnected.connect(_on_disconnect, Qt.ConnectionType.QueuedConnection)
    sink.input_violation.connect(_on_violation)

    threading.Thread(target=_heartbeat, name="ipc-heartbeat", daemon=True).start()
    _log("serving pid=%d proto=%d (qt event loop)" % (os.getpid(), PROTOCOL_VERSION))
    reader.start()
    try:
        app.exec()
    finally:
        stopped.set()
        state.stop_heartbeat.set()
        if getattr(state, "land_ops", None) is not None:
            state.land_ops._completion_stop()
        if state.pack_ops is not None:
            # 打包作业（含 FMOD 构建）取消令牌置位：子进程在 WindowsJob 内随进程收尾。
            state.pack_ops.cancel_all()
        if state.author_ops is not None:
            state.author_ops.cancel_all()
        if state.component_ops is not None:
            state.component_ops.cancel_all()
        if state.local_gsv_ops is not None:
            state.local_gsv_ops.cancel()
        if state.asr_models_ops is not None:
            state.asr_models_ops.cancel_all()
        if state.recent_completion_ops is not None:
            state.recent_completion_ops.stop_all()
        if state.reference_asr_ops is not None:
            state.reference_asr_ops.cancel_all()
        if state.desk_speech is not None:
            state.desk_speech.cancel_all()
        if getattr(state, "tools_ops", None) is not None:
            # 任务 D 的四个面板 + 迁移：收尾必须一起取消，否则安装器子进程
            # （daemon 线程里的 Popen）会在服务退出后继续写 tool/ 树。
            state.tools_ops.cancel_all()
        if state.training_ops is not None:
            # M4.5：设备探测可能还挂着一个 GSV 解释器进程，收尾时杀掉。
            state.training_ops.cancel_probe()
        if stdin is not None or stdout is not None:
            reader.join(timeout=1.0)

    if state.exit_code is None:
        state.exit_code = 0

    if stdin is None and stdout is None:
        # 生产进程终局：跳过解释器 finalize。daemon 读线程可能仍阻塞在
        # stdin BufferedReader.read1 并持有其内部锁（客户端 shutdown 后并不
        # 保证先关管道），正常 finalize 会在 _enter_buffered_busy
        # 上 0xC0000005 崩溃（smoke 门实测）。所有出站帧已逐帧 flush，直接退出。
        os._exit(state.exit_code)
    if state.exit_code == 2:
        # M0 契约：proto 不匹配以 SystemExit(2) 抛出（进程内钉依赖该形态）。
        sys.exit(2)
    return state.exit_code


def main():
    return serve()


if __name__ == "__main__":
    sys.exit(main())
