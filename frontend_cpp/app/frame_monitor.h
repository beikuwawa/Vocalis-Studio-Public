// 运行时帧率监测（M5.1）：挂到 QQuickWindow::frameSwapped，2Hz 发布滚动 FPS。
//
// 为什么不在每帧更新 QML 属性：那会让绑定每帧重算、反而制造渲染负载。时间戳
// 必须在渲染线程的换帧瞬间采样（DirectConnection），否则 GUI 线程一阻塞、
// 排队的帧事件背靠背投递会把间隔压成 ~0µs，滚动窗口 (n-1)/span 会算出高于
// 物理刷新率的 FPS（120Hz 屏实测 130–140）。加锁在记录/发布两侧各做一次纯
// 算术，每 500ms 只在数值变化时 emit 一次。
// label 用「FPS」而非本地化长句；空闲（500ms 无帧）时保留最近值、由徽章减淡。
#pragma once

#include <QElapsedTimer>
#include <QMutex>
#include <QMutexLocker>
#include <QObject>
#include <QString>
#include <QTimer>

#include "app/frame_rate_tracker.h"

class QQuickWindow;

namespace vocalis::app {

class FrameMonitor : public QObject {
  Q_OBJECT
  Q_PROPERTY(int fps READ fps NOTIFY updated)
  Q_PROPERTY(int worstMs READ worstMs NOTIFY updated)
  Q_PROPERTY(int slowFrames READ slowFrames NOTIFY updated)
  Q_PROPERTY(int stallMs READ stallMs NOTIFY updated)
  Q_PROPERTY(bool stallRecent READ stallRecent NOTIFY updated)
  Q_PROPERTY(bool active READ active NOTIFY updated)
  Q_PROPERTY(QString label READ label NOTIFY updated)
  // 0=未采样；1=达标 2=吃紧 3=掉帧（空闲时保留最近会话状态并减淡）
  Q_PROPERTY(int state READ state NOTIFY updated)

 public:
  explicit FrameMonitor(QObject* parent = nullptr);

  void attach(QQuickWindow* window);

  int fps() const { return fps_; }
  int worstMs() const { return worst_ms_; }
  int slowFrames() const { return slow_frames_; }
  int stallMs() const { return stall_ms_; }
  bool stallRecent() const { return stall_recent_; }
  bool active() const { return active_; }
  QString label() const { return label_; }
  int state() const { return state_; }

  // 测试用：不经窗口直接喂帧（单线程测试，绕过 mutex_）。
  FrameRateTracker& tracker() { return tracker_; }
  void publishForTest() { publish(); }
  void recordStallForTest(int ms);
  // 测试用：走渲染线程同一条加锁记录路径，喂显式时间戳（不经窗口与时钟）。
  void recordSwapForTest(qint64 timestamp_us) { recordSwapUs(timestamp_us); }

 signals:
  void updated();

 private:
  // 渲染线程（DirectConnection）在换帧瞬间调用；publish() 在 GUI 线程加锁读。
  void recordSwapUs(qint64 timestamp_us) {
    QMutexLocker lock(&mutex_);
    const qint64 last = tracker_.lastUs();
    // 空闲后的第一帧开启新会话：不把停手/窗口空闲的时间算成掉帧。
    if (last >= 0 && timestamp_us - last > FrameRateTracker::kSessionGapUs) {
      tracker_.reset();
    }
    tracker_.addFrame(timestamp_us);
  }

  void publish();
  void beat();

  FrameRateTracker tracker_;  // 由 mutex_ 保护（渲染线程记录 / GUI 线程发布）
  mutable QMutex mutex_;
  QElapsedTimer clock_;
  QTimer refresh_;
  QTimer heartbeat_;
  QElapsedTimer heartbeat_clock_;
  qint64 heartbeat_last_us_ = -1;
  bool attached_ = false;
  bool warmed_up_ = false;
  int fps_ = 0;
  int worst_ms_ = 0;
  int slow_frames_ = 0;
  int last_fps_ = 0;
  int last_worst_ms_ = 0;
  int last_slow_frames_ = 0;
  bool active_ = false;
  bool stall_recent_ = false;
  int stall_ms_ = 0;
  qint64 stall_at_us_ = -1;
  int state_ = 0;
  QString label_ = QStringLiteral("—");
};

}  // namespace vocalis::app
