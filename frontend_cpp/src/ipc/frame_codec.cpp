#include "ipc/frame_codec.h"

#include <cstring>

namespace vocalis::ipc {

std::string frame_too_large_message(uint64_t declared, uint64_t cap) {
  return "frame " + std::to_string(declared) + " bytes exceeds cap " +
         std::to_string(cap);
}

namespace {

void append_u32le(std::string* out, uint32_t v) {
  out->push_back(static_cast<char>(v & 0xFF));
  out->push_back(static_cast<char>((v >> 8) & 0xFF));
  out->push_back(static_cast<char>((v >> 16) & 0xFF));
  out->push_back(static_cast<char>((v >> 24) & 0xFF));
}

uint32_t read_u32le(const char* p) {
  return static_cast<uint32_t>(static_cast<unsigned char>(p[0])) |
         (static_cast<uint32_t>(static_cast<unsigned char>(p[1])) << 8) |
         (static_cast<uint32_t>(static_cast<unsigned char>(p[2])) << 16) |
         (static_cast<uint32_t>(static_cast<unsigned char>(p[3])) << 24);
}

}  // namespace

std::string encode_frame(const std::string& payload) {
  if (payload.size() > kMaxFrameBytes) {
    throw FrameTooLargeError(
        frame_too_large_message(payload.size(), kMaxFrameBytes));
  }
  std::string frame;
  frame.reserve(4 + payload.size());
  append_u32le(&frame, static_cast<uint32_t>(payload.size()));
  frame.append(payload);
  return frame;
}

void FrameDecoder::feed(const uint8_t* data, size_t n, std::vector<std::string>* out) {
  buf_.append(reinterpret_cast<const char*>(data), n);
  size_t pos = 0;
  const size_t size = buf_.size();
  while (true) {
    if (!have_header_) {
      if (size - pos < 4) break;
      declared_ = read_u32le(buf_.data() + pos);
      if (declared_ > kMaxFrameBytes) {
        throw FrameTooLargeError(frame_too_large_message(declared_, kMaxFrameBytes));
      }
      have_header_ = true;
      pos += 4;
    }
    const size_t remaining = size - pos;
    if (remaining < declared_) break;
    out->emplace_back(buf_, pos, declared_);
    pos += declared_;
    have_header_ = false;
    declared_ = 0;
  }
  buf_.erase(0, pos);
}

}  // namespace vocalis::ipc
