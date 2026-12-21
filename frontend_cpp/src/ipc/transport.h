// 传输适配层（docs/ipc_protocol.md §5）：只负责「子进程 ↔ 字节流」与退出上报。
// 分帧/信封/请求关联在 ServiceChannel（ipc/service_channel.h），编解码在
// frame_codec/envelope。M0 实现 = Win32 匿名管道；M1 起 GUI 用 QProcess 实现
// （src/qt/qprocess_transport.h），两者可互换且共用全部上层。
//
// 线程契约：on_bytes / on_eof / on_error 由实现的内部线程或事件循环线程回调，
// 同一实现内必须串行；回调里不得阻塞等待本通道（会死锁）。
#pragma once

#include <cstdint>
#include <functional>
#include <memory>
#include <string>

namespace vocalis::ipc {

struct TransportSink {
  std::function<void(const char*, size_t)> on_bytes;
  // stdout 已关闭且进程已退出：exit_code 供调用方区分干净收档与异常死亡。
  std::function<void(uint32_t exit_code, const std::string& detail)> on_eof;
  // 读写错误（非 EOF）：调用方映射 pipe_error。
  std::function<void(const std::string& detail)> on_error;
};

class ByteTransport {
 public:
  virtual ~ByteTransport() = default;

  virtual bool start(const std::string& command_line, const std::string& working_dir,
                     TransportSink sink, std::string* err) = 0;
  virtual bool write_all(const std::string& bytes, std::string* err) = 0;
  virtual void terminate() = 0;  // kill -9 语义（TerminateProcess / QProcess::kill）
  virtual bool wait_exit(int timeout_ms, uint32_t* exit_code) = 0;
  virtual int64_t pid() const = 0;
};

std::unique_ptr<ByteTransport> make_win32_pipe_transport();

// 本进程 pid（握手 payload 用；与传输实现解耦）。
int64_t current_process_id();

}  // namespace vocalis::ipc
