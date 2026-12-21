"""IPC v1 帧层：4B 小端长度 + JSON(UTF-8)，与传输介质无关。

契约：docs/ipc_protocol.md §1/§2。C++ 侧镜像实现见 frontend_cpp/src/ipc/，
两侧不一致时以契约为准并双侧同步修。
"""

import json
import struct

# 帧长上限：粗粒度纪律下正常帧远小于此；上限只为防长度头损坏后内存炸裂。
MAX_FRAME_BYTES = 32 * 1024 * 1024

# id 为 64 位内有符号整数（协议 §2）。
MAX_ENVELOPE_ID = 2**63 - 1

PROTOCOL_VERSION = 1

_KINDS = ("req", "rep", "event")


class FrameError(Exception):
    """帧层违约：长度头超限。收端必须立即断连（协议 §1/§4）。"""


class EnvelopeError(Exception):
    """信封违约：字段缺失/类型错/未知 v。服务端转 protocol_error 后继续服务。"""

    def __init__(self, field, detail=""):
        self.field = field
        self.detail = detail
        super().__init__("bad envelope field %r%s" % (field, (": " + detail) if detail else ""))


def encode_frame(obj, *, max_frame_bytes=MAX_FRAME_BYTES):
    """对象 → 一帧字节（4B 小端长度 + 紧凑 JSON UTF-8）。"""
    data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(data) > max_frame_bytes:
        raise FrameError("frame %d bytes exceeds cap %d" % (len(data), max_frame_bytes))
    return struct.pack("<I", len(data)) + data


def decode_frames(obj, *, max_frame_bytes=MAX_FRAME_BYTES):
    """便捷整帧解码（测试用）：解码并 JSON 解析为对象列表。"""
    out = []
    for payload in FrameDecoder(max_frame_bytes=max_frame_bytes).feed(obj):
        out.append(json.loads(payload.decode("utf-8")))
    return out


class FrameDecoder:
    """字节流增量喂入、吐出完整帧的**载荷字节**（不含 4B 长度头）。

    粘包/半包安全：喂入任意切分（包括 1 字节切片）都必须产出同一载荷序列。
    JSON 解析不在这里做——一帧坏载荷不能吞掉同批已解码的好帧（协议 §4），
    调用方逐载荷自行 json.loads 并把解析失败映射为 protocol_error。
    长度头超限立刻抛 FrameError（收端据此断连），不积累对应载荷。
    """

    def __init__(self, *, max_frame_bytes=MAX_FRAME_BYTES):
        self._max = max_frame_bytes
        self._buf = b""
        self._expect = None  # None=还在读长度头；int=当前帧 JSON 字节数

    def feed(self, data):
        payloads = []
        self._buf += data
        while True:
            if self._expect is None:
                if len(self._buf) < 4:
                    break
                (n,) = struct.unpack("<I", self._buf[:4])
                if n > self._max:
                    raise FrameError("peer declared frame %d bytes exceeds cap %d" % (n, self._max))
                self._expect = n
                self._buf = self._buf[4:]
            if len(self._buf) < self._expect:
                break
            payload = self._buf[: self._expect]
            self._buf = self._buf[self._expect :]
            self._expect = None
            payloads.append(payload)
        # 守住内存：等待载荷时缓冲上界 = 已声明帧长；等待长度头时最多 3 字节。
        cap = 4 + self._max if self._expect is not None else 3
        if len(self._buf) > cap:
            raise FrameError("decoder buffer %d exceeds logical cap %d" % (len(self._buf), cap))
        return payloads

    @property
    def pending_bytes(self):
        return len(self._buf)


# ---------------------------------------------------------------------------
# 信封构建（发送侧用；字段见协议 §2）
# ---------------------------------------------------------------------------

def _check_id(i):
    if not isinstance(i, int) or isinstance(i, bool) or not (0 <= i <= MAX_ENVELOPE_ID):
        raise EnvelopeError("id", "must be int in [0, 2^63-1], got %r" % (i,))
    return i


def build_req(msg_id, op, payload):
    return {"v": PROTOCOL_VERSION, "id": _check_id(msg_id), "kind": "req",
            "op": op, "payload": payload}


def build_rep_ok(req, payload):
    return {"v": PROTOCOL_VERSION, "id": req["id"], "kind": "rep",
            "op": req["op"], "ok": True, "payload": payload}


def build_rep_err(req, code, params=None):
    return {"v": PROTOCOL_VERSION, "id": req["id"], "kind": "rep",
            "op": req["op"], "ok": False,
            "payload": {"code": code, "params": dict(params or {})}}


def build_event(op, payload):
    return {"v": PROTOCOL_VERSION, "id": 0, "kind": "event",
            "op": op, "payload": payload}


# ---------------------------------------------------------------------------
# 信封校验（接收侧用；只校验信封骨架，payload schema 归各 op handler）
# ---------------------------------------------------------------------------

def validate_envelope(obj):
    """校验信封骨架，违约抛 EnvelopeError（服务端映射 protocol_error）。"""
    if not isinstance(obj, dict):
        raise EnvelopeError("<root>", "frame is %s, not object" % type(obj).__name__)
    v = obj.get("v")
    if v != PROTOCOL_VERSION:
        # 协议 §4：未知 v 走 protocol_error 后继续服务。
        raise EnvelopeError("v", "unsupported protocol version %r" % (v,))
    kind = obj.get("kind")
    if kind not in _KINDS:
        raise EnvelopeError("kind", "must be one of %s, got %r" % (_KINDS, kind))
    _check_id(obj.get("id"))
    op = obj.get("op")
    if not isinstance(op, str) or not op:
        raise EnvelopeError("op", "must be non-empty string")
    if not isinstance(obj.get("payload"), dict):
        raise EnvelopeError("payload", "must be object")
    if kind == "rep" and not isinstance(obj.get("ok"), bool):
        raise EnvelopeError("ok", "rep requires boolean ok")
    return obj
