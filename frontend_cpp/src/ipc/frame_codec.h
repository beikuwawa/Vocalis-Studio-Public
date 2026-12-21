// IPC v1 帧层（docs/ipc_protocol.md §1）：4B 小端长度 + JSON UTF-8。
// 纯 C++17：不含 Win32/Qt——M1 接 QProcess 时只换传输适配层，本层原样复用。
// 与 Python 侧 voicepack_service/ipc_framing.py 互为镜像，契约以文档为准。
#pragma once

#include <cstdint>
#include <stdexcept>
#include <string>
#include <vector>

namespace vocalis::ipc {

// 帧长上限：粗粒度纪律下正常帧远小于此；上限只防长度头损坏后的内存炸裂。
constexpr uint32_t kMaxFrameBytes = 32u * 1024u * 1024u;

struct FrameTooLargeError : std::runtime_error {
  explicit FrameTooLargeError(const std::string& msg) : std::runtime_error(msg) {}
};

// 对端声明的帧长超限。收端必须立即断连（协议 §1/§4），不得尝试解析。
std::string frame_too_large_message(uint64_t declared, uint64_t cap);

class FrameDecoder {
 public:
  // 字节流增量喂入；产出的完整帧**载荷字节**追加到 out。
  // 任意切分（含逐字节）必须产出同一载荷序列——「无粘包」单元钉。
  // 声明超限立刻抛 FrameTooLargeError。JSON 解析不在这层做（协议 §4：
  // 一帧坏载荷不得吞掉同批好帧），由信封层逐载荷处理。
  void feed(const uint8_t* data, size_t n, std::vector<std::string>* out);

  size_t pending() const { return buf_.size(); }

 private:
  std::string buf_;
  bool have_header_ = false;
  uint32_t declared_ = 0;
};

// 载荷字节 → 一帧完整字节（4B 小端长度头 + 载荷）。超限抛 FrameTooLargeError。
std::string encode_frame(const std::string& payload);

}  // namespace vocalis::ipc
