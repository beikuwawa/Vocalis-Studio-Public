#include "ipc/service_channel.h"

#include <utility>
#include <vector>

namespace vocalis::ipc {
namespace {

constexpr int kHandshakeTimeoutMs = 10000;

}  // namespace

const char* disconnect_reason_name(DisconnectReason r) {
  switch (r) {
    case DisconnectReason::CleanEof: return "clean_eof";
    case DisconnectReason::ProcessDied: return "process_died";
    case DisconnectReason::PipeError: return "pipe_error";
    case DisconnectReason::FrameTooLarge: return "frame_too_large";
  }
  return "?";
}

namespace {
Envelope make_disconnected_rep(int64_t id, const DisconnectInfo& info) {
  Envelope fail_env;
  fail_env.kind = "rep";
  fail_env.ok = false;
  fail_env.id = id;
  json::Value::Object params;
  params["reason"] = json::Value::str(disconnect_reason_name(info.reason));
  params["detail"] = json::Value::str(info.detail);
  json::Value::Object payload;
  payload["code"] = json::Value::str("disconnected");
  payload["params"] = json::Value::object(std::move(params));
  fail_env.payload = json::Value::object(std::move(payload));
  return fail_env;
}
}  // namespace

ServiceChannel::~ServiceChannel() {
  if (transport_) {
    if (!disconnected_.load()) transport_->terminate();
    transport_.reset();  // 传输析构回收句柄/线程；Qt 实现走 deleteLater
  }
}

bool ServiceChannel::start(std::unique_ptr<ByteTransport> transport,
                           const std::string& command_line,
                           const std::string& working_dir, std::string* err) {
  transport_ = std::move(transport);
  TransportSink sink;
  sink.on_bytes = [this](const char* data, size_t n) { on_transport_bytes(data, n); };
  sink.on_eof = [this](uint32_t code, const std::string& detail) {
    on_transport_eof(code, detail);
  };
  sink.on_error = [this](const std::string& detail) { on_transport_error(detail); };
  if (!transport_->start(command_line, working_dir, std::move(sink), err)) {
    transport_.reset();
    return false;
  }
  running_.store(true);
  return true;
}

bool ServiceChannel::spawn(const std::string& command_line,
                           const std::string& working_dir, std::string* err) {
  return start(make_win32_pipe_transport(), command_line, working_dir, err);
}

void ServiceChannel::send_frame(const std::string& payload_bytes) {
  std::string raw;
  try {
    raw = encode_frame(payload_bytes);
  } catch (const FrameTooLargeError&) {
    return;  // 本端构造超限：不发送，调用方由超时/断连面兜底
  }
  std::lock_guard<std::mutex> lk(write_mu_);
  std::string err;
  if (!transport_ || !transport_->write_all(raw, &err)) return;
  std::lock_guard<std::mutex> st(state_mu_);
  stats_.frames_tx += 1;
  stats_.bytes_tx += raw.size();
}

int64_t ServiceChannel::request(const std::string& op, json::Value payload,
                                RepCallback cb) {
  const int64_t id = next_id_.fetch_add(1);
  bool disconnected = false;
  {
    std::lock_guard<std::mutex> st(state_mu_);
    disconnected = disconnected_.load();
    if (!disconnected) {
      inflight_[id] = cb;
      last_client_tx_id_ += 1;
    }
  }
  if (disconnected) {
    // 协议 §5：断连后的未决请求立即显式失败。
    if (cb) cb(make_disconnected_rep(id, disconnect_info()));
    return id;
  }
  send_frame(build_req_bytes(id, op, std::move(payload)));
  return id;
}

bool ServiceChannel::wait_rep(int64_t id, int timeout_ms, Envelope* out) {
  std::unique_lock<std::mutex> lk(state_mu_);
  rep_cv_.wait_for(lk, std::chrono::milliseconds(timeout_ms), [&] {
    return arrived_reps_.count(id) > 0 || disconnected_.load();
  });
  const auto it = arrived_reps_.find(id);
  if (it != arrived_reps_.end()) {
    *out = it->second;
    arrived_reps_.erase(it);
    return true;
  }
  return false;
}

void ServiceChannel::handle_payload(const std::string& payload_bytes) {
  Envelope env;
  EnvelopeError perr;
  if (!parse_envelope(payload_bytes, &env, &perr)) {
    // 服务侧违约：本仓服务不会发出坏信封；显式断连报 PipeError。
    DisconnectInfo info;
    info.reason = DisconnectReason::PipeError;
    info.detail = "service sent bad envelope (" + perr.field + ": " + perr.detail + ")";
    finish(info);
    return;
  }
  {
    std::lock_guard<std::mutex> st(state_mu_);
    stats_.frames_rx += 1;
    stats_.bytes_rx += payload_bytes.size() + 4;
  }
  if (env.kind == "rep") {
    RepCallback cb;
    bool buffer_overflow = false;
    {
      std::lock_guard<std::mutex> st(state_mu_);
      const auto it = inflight_.find(env.id);
      if (it != inflight_.end()) {
        cb = it->second;
        inflight_.erase(it);
      }
      // 只缓冲同步等待型（无回调）请求的应答；回调式即派发即弃，
      // 否则长压测下 arrived_reps_ 无界增长（M0 短压测实测泄漏，已钉）。
      if (!cb) {
        if (arrived_reps_.size() >= 4096) {
          buffer_overflow = true;
        } else {
          arrived_reps_[env.id] = env;
        }
      }
    }
    if (buffer_overflow) {
      DisconnectInfo info;
      info.reason = DisconnectReason::PipeError;
      info.detail = "arrived_rep buffer overflow (rep without waiter)";
      finish(info);
      return;
    }
    rep_cv_.notify_all();
    if (cb) cb(env);
    return;
  }
  if (env.kind == "event") {
    EventCallback cb;
    {
      std::lock_guard<std::mutex> st(state_mu_);
      cb = event_cb_;
    }
    if (cb) cb(env);
    return;
  }
  // 服务收到 rep 只能是服务违约；req 不可能出现（我们不发）。
  DisconnectInfo info;
  info.reason = DisconnectReason::PipeError;
  info.detail = "service sent kind=" + env.kind;
  finish(info);
}

void ServiceChannel::on_transport_bytes(const char* data, size_t n) {
  std::vector<std::string> frames;
  {
    std::lock_guard<std::mutex> lk(decode_mu_);
    try {
      decoder_.feed(reinterpret_cast<const uint8_t*>(data), n, &frames);
    } catch (const FrameTooLargeError& e) {
      DisconnectInfo info;
      info.reason = DisconnectReason::FrameTooLarge;
      info.detail = e.what();
      finish(info);
      if (transport_) transport_->terminate();
      return;
    }
  }
  for (const std::string& payload : frames) {
    if (disconnected_.load()) return;
    handle_payload(payload);
  }
}

void ServiceChannel::on_transport_eof(uint32_t exit_code, const std::string& detail) {
  DisconnectInfo info;
  info.exit_code = exit_code;
  info.detail = detail;
  if (exit_code == 0) {
    info.reason = DisconnectReason::CleanEof;
  } else {
    info.reason = DisconnectReason::ProcessDied;
    if (info.detail.empty()) {
      info.detail = "service exited with code " + std::to_string(exit_code);
    }
  }
  running_.store(false);
  finish(info);
}

void ServiceChannel::on_transport_error(const std::string& detail) {
  DisconnectInfo info;
  info.reason = DisconnectReason::PipeError;
  info.detail = detail;
  running_.store(false);
  finish(info);
}

void ServiceChannel::finish(const DisconnectInfo& info) {
  DisconnectCallback dcb;
  {
    std::lock_guard<std::mutex> st(state_mu_);
    if (disconnected_.load()) return;
    disconnected_.store(true);
    disc_ = info;
    dcb = disc_cb_;
  }
  // 未决请求逐个显式失败（协议 §5：全部回调失败后通道才算关闭）。
  // 回调在锁外执行——回调可能重入 request()/stats()。
  while (true) {
    RepCallback cb;
    int64_t id = -1;
    {
      std::lock_guard<std::mutex> st(state_mu_);
      if (inflight_.empty()) break;
      const auto it = inflight_.begin();
      id = it->first;
      cb = it->second;
      inflight_.erase(it);
    }
    if (cb) cb(make_disconnected_rep(id, info));
  }
  rep_cv_.notify_all();
  if (dcb) dcb(info);
}

bool ServiceChannel::handshake(std::string* err) {
  Envelope rep;
  const int64_t id = request(
      "app.hello",
      [] {
        json::Value::Object p;
        p["proto"] = json::Value::integer(kProtocolVersion);
        p["client"] = json::Value::str("vocalis-cpp/0.1");
        p["pid"] = json::Value::integer(current_process_id());
        return json::Value::object(std::move(p));
      }(),
      nullptr);
  if (!wait_rep(id, kHandshakeTimeoutMs, &rep)) {
    if (disconnected_.load()) {
      const DisconnectInfo info = disconnect_info();
      *err = std::string("handshake: disconnected (") +
             disconnect_reason_name(info.reason) + " " + info.detail + ")";
    } else {
      *err = "handshake: timeout 10s";
    }
    return false;
  }
  if (!rep.ok) {
    *err = "handshake rejected: " + rep_error_code(rep.payload);
    return false;
  }
  const json::Value& proto = rep.payload.at("proto");
  if (!proto.is_int() || proto.as_int() != kProtocolVersion) {
    *err = "handshake: bad proto in ack";
    return false;
  }
  return true;
}

bool ServiceChannel::shutdown(int timeout_ms, uint32_t* exit_code, std::string* err) {
  Envelope rep;
  const int64_t id = request("app.shutdown", json::Value::object({}), nullptr);
  if (!wait_rep(id, timeout_ms, &rep)) {
    *err = "shutdown: no rep (timeout or disconnected)";
    return false;
  }
  if (!rep.ok) {
    *err = "shutdown rejected: " + rep_error_code(rep.payload);
    return false;
  }
  uint32_t code = 0;
  if (!transport_ || !transport_->wait_exit(timeout_ms, &code)) {
    *err = "shutdown: process did not exit in time";
    return false;
  }
  if (exit_code) *exit_code = code;
  return code == 0;
}

void ServiceChannel::kill9() {
  if (transport_) transport_->terminate();
}

void ServiceChannel::set_event_callback(EventCallback cb) {
  std::lock_guard<std::mutex> st(state_mu_);
  event_cb_ = std::move(cb);
}

void ServiceChannel::set_disconnect_callback(DisconnectCallback cb) {
  std::lock_guard<std::mutex> st(state_mu_);
  disc_cb_ = std::move(cb);
}

DisconnectInfo ServiceChannel::disconnect_info() const {
  std::lock_guard<std::mutex> st(state_mu_);
  return disc_;
}

ChannelStats ServiceChannel::stats() const {
  std::lock_guard<std::mutex> st(state_mu_);
  return stats_;
}

uint64_t ServiceChannel::inflight_count() const {
  std::lock_guard<std::mutex> st(state_mu_);
  return inflight_.size();
}

}  // namespace vocalis::ipc
