// IPC v1 信封层（docs/ipc_protocol.md §2）：帧载荷字节 ↔ 类型化信封。
// 服务只回消息码 + 参数，不回成文文案（本地化在 C++ 侧三语目录做）。
#pragma once

#include <cstdint>
#include <limits>
#include <string>

#include "ipc/json.h"

namespace vocalis::ipc {

constexpr int64_t kProtocolVersion = 1;
constexpr int64_t kMaxEnvelopeId = std::numeric_limits<int64_t>::max();
constexpr int64_t kEventId = 0;

struct Envelope {
  int64_t v = 0;
  int64_t id = 0;
  std::string kind;  // "req" | "rep" | "event"
  std::string op;
  bool ok = false;  // 仅 rep
  json::Value payload;
};

struct EnvelopeError {
  std::string field;
  std::string detail;
};

// 载荷字节 → 信封。骨架校验失败返回 false 并填 err（协议 §4 bad_envelope）。
bool parse_envelope(const std::string& payload_bytes, Envelope* out, EnvelopeError* err);

std::string build_req_bytes(int64_t id, const std::string& op, json::Value payload);
std::string build_rep_ok_bytes(const Envelope& req, json::Value payload);
std::string build_rep_err_bytes(const Envelope& req, const std::string& code, json::Value params);
std::string build_event_bytes(const std::string& op, json::Value payload);

// rep 失败 payload 的取码便捷（code 稳定消息码，params 给文案模板）。
std::string rep_error_code(const json::Value& rep_payload);

}  // namespace vocalis::ipc
