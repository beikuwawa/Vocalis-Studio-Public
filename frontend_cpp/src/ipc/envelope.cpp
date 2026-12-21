#include "ipc/envelope.h"

namespace vocalis::ipc {
namespace {

bool is_kind(const std::string& k) {
  return k == "req" || k == "rep" || k == "event";
}

}  // namespace

bool parse_envelope(const std::string& payload_bytes, Envelope* out, EnvelopeError* err) {
  json::Value v;
  std::string jerr;
  if (!json::parse(payload_bytes, &v, &jerr)) {
    err->field = "<json>";
    err->detail = jerr;
    return false;
  }
  if (!v.is_object()) {
    err->field = "<root>";
    err->detail = "frame is not an object";
    return false;
  }
  const json::Value& ver = v.at("v");
  if (!ver.is_int() || ver.as_int() != kProtocolVersion) {
    err->field = "v";
    err->detail = "unsupported protocol version";
    return false;
  }
  const json::Value& kind = v.at("kind");
  if (!kind.is_string() || !is_kind(kind.as_string())) {
    err->field = "kind";
    err->detail = "must be req|rep|event";
    return false;
  }
  const json::Value& id = v.at("id");
  if (!id.is_int() || id.as_int() < 0 || id.as_int() > kMaxEnvelopeId) {
    err->field = "id";
    err->detail = "must be int in [0, 2^63-1]";
    return false;
  }
  const json::Value& op = v.at("op");
  if (!op.is_string() || op.as_string().empty()) {
    err->field = "op";
    err->detail = "must be non-empty string";
    return false;
  }
  const json::Value& payload = v.at("payload");
  if (!payload.is_object()) {
    err->field = "payload";
    err->detail = "must be object";
    return false;
  }
  out->v = ver.as_int();
  out->id = id.as_int();
  out->kind = kind.as_string();
  out->op = op.as_string();
  out->payload = payload;
  if (out->kind == "rep") {
    const json::Value& ok = v.at("ok");
    if (!ok.is_bool()) {
      err->field = "ok";
      err->detail = "rep requires boolean ok";
      return false;
    }
    out->ok = ok.as_bool();
  }
  return true;
}

std::string build_req_bytes(int64_t id, const std::string& op, json::Value payload) {
  json::Value::Object members;
  members["v"] = json::Value::integer(kProtocolVersion);
  members["id"] = json::Value::integer(id);
  members["kind"] = json::Value::str("req");
  members["op"] = json::Value::str(op);
  members["payload"] = std::move(payload);
  return json::dumps(json::Value::object(std::move(members)));
}

std::string build_rep_ok_bytes(const Envelope& req, json::Value payload) {
  json::Value::Object members;
  members["v"] = json::Value::integer(kProtocolVersion);
  members["id"] = json::Value::integer(req.id);
  members["kind"] = json::Value::str("rep");
  members["op"] = json::Value::str(req.op);
  members["ok"] = json::Value::boolean(true);
  members["payload"] = std::move(payload);
  return json::dumps(json::Value::object(std::move(members)));
}

std::string build_rep_err_bytes(const Envelope& req, const std::string& code, json::Value params) {
  json::Value::Object payload;
  payload["code"] = json::Value::str(code);
  payload["params"] = std::move(params);
  json::Value::Object members;
  members["v"] = json::Value::integer(kProtocolVersion);
  members["id"] = json::Value::integer(req.id);
  members["kind"] = json::Value::str("rep");
  members["op"] = json::Value::str(req.op);
  members["ok"] = json::Value::boolean(false);
  members["payload"] = json::Value::object(std::move(payload));
  return json::dumps(json::Value::object(std::move(members)));
}

std::string build_event_bytes(const std::string& op, json::Value payload) {
  json::Value::Object members;
  members["v"] = json::Value::integer(kProtocolVersion);
  members["id"] = json::Value::integer(kEventId);
  members["kind"] = json::Value::str("event");
  members["op"] = json::Value::str(op);
  members["payload"] = std::move(payload);
  return json::dumps(json::Value::object(std::move(members)));
}

std::string rep_error_code(const json::Value& rep_payload) {
  const json::Value& code = rep_payload.at("code");
  return code.is_string() ? code.as_string() : std::string();
}

}  // namespace vocalis::ipc
