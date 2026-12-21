// M1 传输适配：QProcess 实现（docs/ipc_protocol.md §5 的「只换传输层」）。
// stdout 帧流由 readyRead 在 Qt 事件循环线程派发（GUI 线程），stderr 直通日志。
// 因此**不得**在 GUI 线程用 ServiceChannel::wait_rep / handshake / shutdown 这类
// 阻塞等待——reply 只能在同一线程的事件循环里到达（会自锁）。GUI 侧一律走
// 回调（ServiceClient），阻塞便捷方法仅供 harness / 无 GUI 场景。
#pragma once

#include <QObject>
#include <QProcess>

#include "ipc/transport.h"

namespace vocalis::qt {

class QProcessTransport : public QObject, public ipc::ByteTransport {
  Q_OBJECT

 public:
  explicit QProcessTransport(QObject* parent = nullptr);
  ~QProcessTransport() override;

  bool start(const std::string& command_line, const std::string& working_dir,
             ipc::TransportSink sink, std::string* err) override;
  bool write_all(const std::string& bytes, std::string* err) override;
  void terminate() override;
  bool wait_exit(int timeout_ms, uint32_t* exit_code) override;
  int64_t pid() const override;

 private:
  void drain_stdout();

  QProcess* proc_ = nullptr;  // 子对象；析构走 deleteLater（项目硬约束）
  ipc::TransportSink sink_;
  bool eof_reported_ = false;
};

}  // namespace vocalis::qt
