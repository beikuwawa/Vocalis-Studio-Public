// 帧率统计（纯值对象，无 Qt GUI 依赖，单元测试直接喂时间戳）。
//
// 口径：滚动窗口内 (帧数-1) / 首末时间差 = FPS；worstMs 是窗口内最长间隔；
// slowFrames 只数「明显掉帧」（>25ms，60Hz 下丢一帧≈33ms），避免把 vsync
// 的 16.6–17ms 抖动全记成掉帧。active 表示 500ms 内仍有帧，用于区分空闲。
#pragma once

#include <QVector>

#include <algorithm>

namespace vocalis::app {

class FrameRateTracker {
 public:
  static constexpr qint64 kSlowFrameUs = 25000;
  static constexpr qint64 kIdleUs = 500000;
  // 两帧间隔超过 50ms（约 3 帧@60Hz）视为「新渲染会话」：停手/空闲后的
  // 第一帧不把等待时间算成掉帧；真正的 GUI 阻塞由 FrameMonitor 的心跳单独检测。
  static constexpr qint64 kSessionGapUs = 50000;
  static constexpr int kWindowIntervals = 120;

  void reset() { stamps_.clear(); }

  void addFrame(qint64 timestamp_us) {
    stamps_.push_back(timestamp_us);
    if (stamps_.size() > kWindowIntervals + 1) {
      stamps_.remove(0, stamps_.size() - (kWindowIntervals + 1));
    }
  }

  qint64 lastUs() const { return stamps_.isEmpty() ? -1 : stamps_.last(); }

  int fps() const {
    if (stamps_.size() < 2) return 0;
    const qint64 span = stamps_.last() - stamps_.first();
    if (span <= 0) return 0;
    const double value = (stamps_.size() - 1) * 1000000.0 / static_cast<double>(span);
    const int rounded = static_cast<int>(value + 0.5);
    return std::clamp(rounded, 0, 999);
  }

  int worstMs() const {
    qint64 worst = 0;
    for (int i = 1; i < stamps_.size(); ++i) {
      worst = std::max(worst, stamps_.at(i) - stamps_.at(i - 1));
    }
    return static_cast<int>((worst + 500) / 1000);
  }

  int slowFrames() const {
    int slow = 0;
    for (int i = 1; i < stamps_.size(); ++i) {
      if (stamps_.at(i) - stamps_.at(i - 1) > kSlowFrameUs) ++slow;
    }
    return slow;
  }

  bool active(qint64 now_us) const {
    return !stamps_.isEmpty() && now_us - stamps_.last() <= kIdleUs;
  }

 private:
  QVector<qint64> stamps_;
};

}  // namespace vocalis::app
