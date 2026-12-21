// M0 传输适配：Win32 匿名管道 + 进程句柄。读泵在独立线程回调 sink。
// 上层（ServiceChannel）与协议契约无关此实现；GUI 侧改用 QProcess（M1）。
#include <atomic>
#include <thread>
#include <utility>
#include <vector>

#include "ipc/transport.h"

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

namespace vocalis::ipc {
namespace {

constexpr DWORD kReadBufBytes = 64 * 1024;
constexpr DWORD kExitWaitMs = 5000;

std::string last_error_message(DWORD code) {
  char* msg = nullptr;
  const DWORD n = FormatMessageA(
      FORMAT_MESSAGE_ALLOCATE_BUFFER | FORMAT_MESSAGE_FROM_SYSTEM |
          FORMAT_MESSAGE_IGNORE_INSERTS,
      nullptr, code, MAKELANGID(LANG_NEUTRAL, SUBLANG_DEFAULT),
      reinterpret_cast<LPSTR>(&msg), 0, nullptr);
  std::string out = "win32 error " + std::to_string(code);
  if (n > 0 && msg) {
    out += ": ";
    out.append(msg, n);
    LocalFree(msg);
  }
  return out;
}

std::wstring widen(const std::string& s) {
  if (s.empty()) return std::wstring();
  const int n = MultiByteToWideChar(CP_UTF8, 0, s.c_str(), -1, nullptr, 0);
  std::wstring out(n > 0 ? n - 1 : 0, L'\0');
  if (n > 1) MultiByteToWideChar(CP_UTF8, 0, s.c_str(), -1, out.data(), n);
  return out;
}

class Win32PipeTransport final : public ByteTransport {
 public:
  ~Win32PipeTransport() override {
    if (running_.load()) terminate();
    if (reader_.joinable()) reader_.join();
    if (stdin_w_) CloseHandle(stdin_w_);
    if (stdout_r_) CloseHandle(stdout_r_);
    if (proc_) CloseHandle(proc_);
  }

  bool start(const std::string& command_line, const std::string& working_dir,
             TransportSink sink, std::string* err) override {
    sink_ = std::move(sink);
    SECURITY_ATTRIBUTES sa{};
    sa.nLength = sizeof(sa);
    sa.bInheritHandle = TRUE;

    // 子进程 stdin：读端给子进程，写端留在父进程（不可继承）。
    HANDLE child_stdin_r = nullptr;
    HANDLE parent_stdin_w = nullptr;
    if (!CreatePipe(&child_stdin_r, &parent_stdin_w, &sa, 0)) {
      *err = "CreatePipe(stdin): " + last_error_message(GetLastError());
      return false;
    }
    HANDLE parent_stdout_r = nullptr;
    HANDLE child_stdout_w = nullptr;
    if (!CreatePipe(&parent_stdout_r, &child_stdout_w, &sa, 0)) {
      *err = "CreatePipe(stdout): " + last_error_message(GetLastError());
      CloseHandle(child_stdin_r);
      CloseHandle(parent_stdin_w);
      return false;
    }
    SetHandleInformation(parent_stdin_w, HANDLE_FLAG_INHERIT, 0);
    SetHandleInformation(parent_stdout_r, HANDLE_FLAG_INHERIT, 0);

    // stderr：父进程 stderr 的可继承副本（服务日志直通诊断终端）。
    HANDLE child_stderr = nullptr;
    const HANDLE parent_stderr = GetStdHandle(STD_ERROR_HANDLE);
    if (parent_stderr && parent_stderr != INVALID_HANDLE_VALUE) {
      DuplicateHandle(GetCurrentProcess(), parent_stderr, GetCurrentProcess(),
                      &child_stderr, 0, TRUE, DUPLICATE_SAME_ACCESS);
    }

    STARTUPINFOW si{};
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdInput = child_stdin_r;
    si.hStdOutput = child_stdout_w;
    si.hStdError = child_stderr ? child_stderr : child_stdout_w;

    PROCESS_INFORMATION pi{};
    std::wstring cmdline = widen(command_line);  // CreateProcessW 要求可写缓冲
    const std::wstring cwd = widen(working_dir);
    const BOOL ok = CreateProcessW(nullptr, cmdline.data(), nullptr, nullptr, TRUE, 0,
                                   nullptr, cwd.empty() ? nullptr : cwd.c_str(), &si, &pi);
    CloseHandle(child_stdin_r);
    CloseHandle(child_stdout_w);
    if (child_stderr) CloseHandle(child_stderr);
    if (!ok) {
      *err = "CreateProcessW: " + last_error_message(GetLastError());
      CloseHandle(parent_stdin_w);
      CloseHandle(parent_stdout_r);
      return false;
    }
    CloseHandle(pi.hThread);
    proc_ = pi.hProcess;
    pid_ = static_cast<int64_t>(pi.dwProcessId);
    stdin_w_ = parent_stdin_w;
    stdout_r_ = parent_stdout_r;
    running_.store(true);
    reader_ = std::thread([this] { reader_loop(); });
    return true;
  }

  bool write_all(const std::string& bytes, std::string* err) override {
    size_t written = 0;
    while (written < bytes.size()) {
      DWORD chunk = 0;
      if (!WriteFile(stdin_w_, bytes.data() + written,
                     static_cast<DWORD>(bytes.size() - written), &chunk, nullptr) ||
          chunk == 0) {
        if (err) *err = "WriteFile failed";
        return false;
      }
      written += chunk;
    }
    return true;
  }

  void terminate() override {
    if (proc_) TerminateProcess(proc_, 1);
  }

  bool wait_exit(int timeout_ms, uint32_t* exit_code) override {
    if (!proc_) return false;
    const DWORD w = WaitForSingleObject(proc_, static_cast<DWORD>(timeout_ms));
    if (w != WAIT_OBJECT_0) return false;
    DWORD code = 0;
    GetExitCodeProcess(proc_, &code);
    if (exit_code) *exit_code = code;
    return true;
  }

  int64_t pid() const override { return pid_; }

 private:
  void reader_loop() {
    std::vector<char> buf(kReadBufBytes);
    while (true) {
      DWORD got = 0;
      const BOOL ok = ReadFile(stdout_r_, buf.data(), kReadBufBytes, &got, nullptr);
      if (!ok || got == 0) {
        const DWORD err_code = GetLastError();
        if ((ok && got == 0) || err_code == ERROR_BROKEN_PIPE) {
          const DWORD w = WaitForSingleObject(proc_, kExitWaitMs);
          DWORD code = 0;
          GetExitCodeProcess(proc_, &code);
          std::string detail;
          if (w != WAIT_OBJECT_0) detail = "pipe EOF but process did not exit in 5s";
          else if (code != 0) detail = "service exited with code " + std::to_string(code);
          running_.store(false);
          if (sink_.on_eof) sink_.on_eof(code, detail);
        } else {
          running_.store(false);
          if (sink_.on_error) sink_.on_error(last_error_message(err_code));
        }
        return;
      }
      if (sink_.on_bytes) sink_.on_bytes(buf.data(), got);
    }
  }

  TransportSink sink_;
  HANDLE proc_ = nullptr;
  HANDLE stdin_w_ = nullptr;
  HANDLE stdout_r_ = nullptr;
  int64_t pid_ = 0;
  std::atomic<bool> running_{false};
  std::thread reader_;
};

}  // namespace

std::unique_ptr<ByteTransport> make_win32_pipe_transport() {
  return std::unique_ptr<ByteTransport>(new Win32PipeTransport());
}

int64_t current_process_id() {
  return static_cast<int64_t>(GetCurrentProcessId());
}

}  // namespace vocalis::ipc
