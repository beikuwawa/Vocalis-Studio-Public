// 客户端通道（docs/ipc_protocol.md §5）：握手、请求关联、事件派发、显式断连。
// 传输由 ByteTransport 注入（M0 = Win32 管道，M1 = QProcess），本类只做协议层，
// 因此两个前端共用同一套语义与回归钉。
//
// 线程模型：传输实现决定回调线程（Win32 读泵线程 / Qt 事件循环线程）；
// 回调里不得做阻塞等待本通道的事。
#pragma once

#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <string>

#include "ipc/envelope.h"
#include "ipc/frame_codec.h"
#include "ipc/transport.h"

namespace vocalis::ipc {

enum class DisconnectReason {
  CleanEof,       // 服务退出码 0（shutdown / 客户端 EOF）
  ProcessDied,    // 非零退出码或被杀（kill -9 → 显式报断连，禁止静默）
  PipeError,      // 读写错误（非 EOF）
  FrameTooLarge,  // 对端声明帧超限（协议 §1 立即断连）
};

struct DisconnectInfo {
  DisconnectReason reason = DisconnectReason::CleanEof;
  std::string detail;
  uint32_t exit_code = 0;
};

const char* disconnect_reason_name(DisconnectReason r);

struct ChannelStats {
  uint64_t frames_tx = 0;
  uint64_t frames_rx = 0;
  uint64_t bytes_tx = 0;
  uint64_t bytes_rx = 0;
};

class ServiceChannel {
 public:
  using RepCallback = std::function<void(const Envelope&)>;
  using EventCallback = std::function<void(const Envelope&)>;
  using DisconnectCallback = std::function<void(const DisconnectInfo&)>;

  ServiceChannel() = default;
  ~ServiceChannel();
  ServiceChannel(const ServiceChannel&) = delete;
  ServiceChannel& operator=(const ServiceChannel&) = delete;

  // 注入传输实现并拉起子进程。command_line 为 UTF-8 命令行（含参数）。
  bool start(std::unique_ptr<ByteTransport> transport, const std::string& command_line,
             const std::string& working_dir, std::string* err);
  // 默认 Win32 管道实现（harness/无 Qt 场景）。
  bool spawn(const std::string& command_line, const std::string& working_dir,
             std::string* err);
  // app.hello 握手（10s 上界）。false 时 err 给原因（含 proto_mismatch）。
  bool handshake(std::string* err);

  // 流水线安全：未收到 rep 前可继续发。返回分配的 id；通道已断连时立即以
  // disconnected 失败回调。
  int64_t request(const std::string& op, json::Value payload, RepCallback cb);

  void set_event_callback(EventCallback cb);
  void set_disconnect_callback(DisconnectCallback cb);

  // 同步便捷：等某 id 的 rep。true 时 *out 为应答；false = 超时或已断连。
  bool wait_rep(int64_t id, int timeout_ms, Envelope* out);

  // app.shutdown → 等 rep + 进程退出码 0。
  bool shutdown(int timeout_ms, uint32_t* exit_code, std::string* err);

  void kill9();  // 传输层 terminate（kill -9 语义）

  bool running() const { return running_.load(); }
  bool disconnected() const { return disconnected_.load(); }
  DisconnectInfo disconnect_info() const;
  ChannelStats stats() const;
  uint64_t inflight_count() const;
  int64_t service_pid() const { return transport_ ? transport_->pid() : 0; }

 private:
  void on_transport_bytes(const char* data, size_t n);
  void on_transport_eof(uint32_t exit_code, const std::string& detail);
  void on_transport_error(const std::string& detail);
  void handle_payload(const std::string& payload_bytes);
  void finish(const DisconnectInfo& info);  // 断连收尾：失败未决 + 通知
  void send_frame(const std::string& payload_bytes);

  std::unique_ptr<ByteTransport> transport_;
  FrameDecoder decoder_;
  std::mutex decode_mu_;  // 保护 decoder_（喂入来自传输线程）
  std::atomic<bool> running_{false};
  std::atomic<bool> disconnected_{false};

  mutable std::mutex state_mu_;
  std::map<int64_t, RepCallback> inflight_;
  std::map<int64_t, Envelope> arrived_reps_;
  std::condition_variable rep_cv_;
  EventCallback event_cb_;
  DisconnectCallback disc_cb_;
  DisconnectInfo disc_;
  ChannelStats stats_;
  int64_t last_client_tx_id_ = 0;  // 帧守恒核对用：客户端发出的 req 数

  std::mutex write_mu_;
  std::atomic<int64_t> next_id_{1};
};

}  // namespace vocalis::ipc
