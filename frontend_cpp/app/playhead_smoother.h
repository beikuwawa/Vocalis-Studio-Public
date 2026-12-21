// 播放头推算（任务二）：把「每 ~62ms 才到一次的真实位置」变成每帧都可读的
// 显示位置。纯算术，不碰 Qt 对象，便于单测。
//
// 依据（一级）：QTimer 文档「For Qt::PreciseTimer, QTimer will try to keep the accuracy at
// 1 millisecond. Precise timers will also never time out earlier than expected.」
// https://doc.qt.io/qt-6/qtimer.html —— 但播放器自己的 50ms PreciseTimer 位置更新
// 实际落在 ~62.5ms（= 4 × 15.625ms 系统节拍），说明光靠 QTimer 拿不到 100 次/秒，
// 所以逐帧推进由 QQuickWindow::afterAnimating 驱动（见 video_preview_item.cpp 的依据）。
//
// 时钟：QElapsedTimer 文档「unlike QTime, QElapsedTimer tries to use monotonic clocks if
// possible」https://doc.qt.io/qt-6/qelapsedtimer.html —— 用单调时钟推算，不受系统对时影响。
#pragma once

#include <cmath>

namespace vocalis::app {

class PlayheadSmoother {
 public:
  // 误差超过它就直接对齐（任务要求「例如超过 100 毫秒」）。
  static constexpr double kSnapMs = 100.0;
  // 这么久没有真实位置就当播放器卡住，停在原地不再往前跑（≈ 4 次正常更新间隔）。
  static constexpr int kStallMs = 250;
  // 残差衰减时间常数：残差按 2^(-dt/tau) 收敛，肉眼看不到跳。
  static constexpr double kSettleMs = 200.0;

  // 开始推算：以 ms 为锚点（真实位置），now 为单调时钟毫秒。
  void start(int ms, qint64 now_ms) {
    active_ = true;
    pos_ = ms;
    anchor_pos_ = ms;
    anchor_clock_ = now_ms;
    last_real_ = now_ms;
    last_advance_ = now_ms;
    offset_ = 0.0;
    frozen_ = false;
  }

  // 停止推算并停在真实位置（暂停 / 播完 / 不可见）。
  void stop(int ms) {
    active_ = false;
    pos_ = ms;
    offset_ = 0.0;
    frozen_ = false;
  }

  // 用户主动定位：直接跳（拖动擦洗不该有平滑）。
  void snap(int ms, qint64 now_ms) {
    pos_ = ms;
    anchor_pos_ = ms;
    anchor_clock_ = now_ms;
    last_real_ = now_ms;
    last_advance_ = now_ms;
    offset_ = 0.0;
    frozen_ = false;
  }

  // 一次真实位置更新（播放器 positionChanged）。
  void noteReal(int ms, qint64 now_ms) {
    last_real_ = now_ms;
    if (!active_) {
      start(ms, now_ms);
      return;
    }
    if (frozen_) {
      // 刚从「卡住」恢复：卡住期间媒体时间没有前进，不能拿旧锚点外推，
      // 直接对齐到播放器现在报的位置（卡住期间本该走的那段不补动画）。
      frozen_ = false;
      snap(ms, now_ms);
      return;
    }
    const double predicted = anchor_pos_ + double(now_ms - anchor_clock_) + offset_;
    const double error = double(ms) - predicted;
    // 误差小：保留反向残差让它自然衰减，画面不跳；误差大：直接对齐。
    if (std::fabs(error) > kSnapMs) {
      offset_ = 0.0;
      pos_ = ms;
    } else {
      offset_ = predicted - double(ms);
    }
    anchor_pos_ = ms;
    anchor_clock_ = now_ms;
    last_advance_ = now_ms;
  }

  // 推进到 now（每帧一次）。返回此刻该画的位置。
  int advance(qint64 now_ms) {
    if (!active_) return pos_;
    if (now_ms - last_real_ > kStallMs) {
      // 播放器卡住：停在原处，锚点跟到现在，恢复时不会凭旧锚点一下跳出去。
      frozen_ = true;
      anchor_pos_ = pos_;
      anchor_clock_ = now_ms;
      last_advance_ = now_ms;
      offset_ = 0.0;
      return pos_;
    }
    const double dt = double(now_ms - last_advance_);
    last_advance_ = now_ms;
    if (dt > 0.0 && offset_ != 0.0) offset_ *= std::pow(0.5, dt / kSettleMs);
    pos_ = int(std::lround(anchor_pos_ + double(now_ms - anchor_clock_) + offset_));
    return pos_;
  }

  bool active() const { return active_; }
  int position() const { return pos_; }
  // 距上次真实更新的毫秒数（场景判「卡住」用）。
  qint64 sinceRealMs(qint64 now_ms) const { return now_ms - last_real_; }

 private:
  bool active_ = false;
  int pos_ = 0;
  int anchor_pos_ = 0;
  qint64 anchor_clock_ = 0;
  qint64 last_real_ = 0;
  qint64 last_advance_ = 0;
  double offset_ = 0.0;  // 推算与真实之间的残差，按 kSettleMs 指数衰减
  bool frozen_ = false;  // 处于「卡住冻结」，下一步真实更新要直接对齐
};

}  // namespace vocalis::app
