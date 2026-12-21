#include "qt/qprocess_transport.h"

#include <QByteArray>
#include <QString>

namespace vocalis::qt {

QProcessTransport::QProcessTransport(QObject* parent) : QObject(parent) {
  proc_ = new QProcess(this);
  proc_->setProcessChannelMode(QProcess::ForwardedErrorChannel);
  connect(proc_, &QProcess::readyReadStandardOutput, this,
          [this] { drain_stdout(); });
  connect(proc_, &QProcess::finished, this,
          [this](int exit_code, QProcess::ExitStatus status) {
            drain_stdout();
            if (eof_reported_) return;
            eof_reported_ = true;
            const uint32_t code =
                status == QProcess::CrashExit ? 1u : static_cast<uint32_t>(exit_code);
            std::string detail;
            if (status == QProcess::CrashExit) detail = "service crashed or was killed";
            if (sink_.on_eof) sink_.on_eof(code, detail);
          });
  connect(proc_, &QProcess::errorOccurred, this, [this](QProcess::ProcessError err) {
    if (err == QProcess::FailedToStart && sink_.on_error) {
      sink_.on_error("QProcess: failed to start (" +
                     proc_->errorString().toStdString() + ")");
    }
  });
}

QProcessTransport::~QProcessTransport() {
  if (!proc_) return;
  proc_->disconnect(this);
  if (proc_->state() != QProcess::NotRunning) proc_->kill();
  proc_->setParent(nullptr);
  proc_->deleteLater();  // 硬约束：QProcess 释放只用 deleteLater
  proc_ = nullptr;
}

bool QProcessTransport::start(const std::string& command_line,
                              const std::string& working_dir, ipc::TransportSink sink,
                              std::string* err) {
  sink_ = std::move(sink);
  if (!working_dir.empty()) {
    proc_->setWorkingDirectory(QString::fromStdString(working_dir));
  }
  proc_->startCommand(QString::fromStdString(command_line));
  if (!proc_->waitForStarted(10000)) {
    if (err) *err = "QProcess: start failed (" + proc_->errorString().toStdString() + ")";
    return false;
  }
  return true;
}

bool QProcessTransport::write_all(const std::string& bytes, std::string* err) {
  if (!proc_ || proc_->state() != QProcess::Running) {
    if (err) *err = "QProcess: not running";
    return false;
  }
  const qint64 n = proc_->write(bytes.data(), static_cast<qint64>(bytes.size()));
  if (n != static_cast<qint64>(bytes.size())) {
    if (err) *err = "QProcess: short write";
    return false;
  }
  return true;
}

void QProcessTransport::terminate() {
  if (proc_ && proc_->state() != QProcess::NotRunning) proc_->kill();
}

bool QProcessTransport::wait_exit(int timeout_ms, uint32_t* exit_code) {
  if (!proc_) return false;
  // 先把已缓冲的写刷出去，再等退出（GUI 线程阻塞调用者需自行保证不进事件循环）。
  proc_->waitForBytesWritten(timeout_ms);
  if (!proc_->waitForFinished(timeout_ms)) return false;
  if (exit_code) {
    *exit_code = proc_->exitStatus() == QProcess::CrashExit
                     ? 1u
                     : static_cast<uint32_t>(proc_->exitCode());
  }
  return true;
}

int64_t QProcessTransport::pid() const {
  return proc_ ? static_cast<int64_t>(proc_->processId()) : 0;
}

void QProcessTransport::drain_stdout() {
  const QByteArray chunk = proc_->readAllStandardOutput();
  if (chunk.isEmpty()) return;
  if (sink_.on_bytes) sink_.on_bytes(chunk.constData(), static_cast<size_t>(chunk.size()));
}

}  // namespace vocalis::qt
