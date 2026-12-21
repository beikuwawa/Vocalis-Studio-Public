#include "app/frame_monitor.h"

#include <QQuickWindow>

#include <cstdio>

namespace vocalis::app {
namespace {
constexpr qint64 kStallUs = 250000;      // 心跳延迟超过 250ms 视为 GUI 阻塞
constexpr qint64 kStallRecentUs = 3000000;  // 红色警示保留 3s
constexpr qint64 kSleepUs = 5000000;     // 系统休眠/挂起不算 GUI 卡顿
constexpr qint64 kStallWarmupUs = 1000000;  // 启动首帧/着色器编译不判 UI 卡顿
}  // namespace

FrameMonitor::FrameMonitor(QObject* parent) : QObject(parent) {
  refresh_.setInterval(500);
  refresh_.setSingleShot(false);
  connect(&refresh_, &QTimer::timeout, this, &FrameMonitor::publish);

  heartbeat_.setInterval(100);
  heartbeat_.setSingleShot(false);
  connect(&heartbeat_, &QTimer::timeout, this, &FrameMonitor::beat);
}

void FrameMonitor::attach(QQuickWindow* window) {
  if (!window || attached_) return;
  attached_ = true;
  clock_.start();
  // frameSwapped 在渲染线程发出，时间戳必须在换帧瞬间采样：旧实现走默认排队
  // 连接（GUI 线程投递时才取 now），GUI 线程一阻塞、多帧事件背靠背投递，间隔
  // 被压成 ~0µs，(n-1)/span 会算出高于物理刷新率的值（120Hz 屏实测 130–140）。
  // DirectConnection + 互斥锁与 main.cpp 的帧探针（--frame-probe）同一模式。
  QObject::connect(
      window, &QQuickWindow::frameSwapped, this,
      [this] { recordSwapUs(clock_.nsecsElapsed() / 1000); },
      Qt::DirectConnection);
  heartbeat_clock_.start();
  heartbeat_last_us_ = heartbeat_clock_.nsecsElapsed() / 1000;
  refresh_.start();
  heartbeat_.start();
}

void FrameMonitor::beat() {
  const qint64 now = heartbeat_clock_.nsecsElapsed() / 1000;
  const qint64 last = heartbeat_last_us_;
  heartbeat_last_us_ = now;
  if (last < 0) return;
  const qint64 gap = now - last;
  if (gap > kStallUs && gap < kSleepUs) {
    const int ms = static_cast<int>((gap + 500) / 1000);
    if (now - gap < kStallWarmupUs) {
      // 启动首帧可能因着色器/字体/页面首次实例化阻塞 200ms+；只记日志，
      // 不点亮徽章（否则每次启动都像掉帧）。
      std::fprintf(stderr, "FRAME_STALL_WARMUP %dms at %.2fs\n", ms,
                   now / 1000000.0);
      std::fflush(stderr);
      return;
    }
    stall_ms_ = ms;
    stall_at_us_ = now;
    // 只在真卡顿时打一行（诊断/帧门用，正常 UI 不刷屏）。
    std::fprintf(stderr, "FRAME_STALL %dms at %.2fs\n", stall_ms_,
                 now / 1000000.0);
    std::fflush(stderr);
  }
}

void FrameMonitor::recordStallForTest(int ms) {
  stall_ms_ = ms;
  stall_at_us_ = 0;
}

void FrameMonitor::publish() {
  const qint64 now = clock_.isValid() ? clock_.nsecsElapsed() / 1000 : 0;
  // 启动首帧/页面首次实例化期间不发布曲线；预热结束后清空启动帧，
  // 避免徽章一启动就报红（卡顿另有 FRAME_STALL_WARMUP 日志）。
  if (attached_ && now < kStallWarmupUs) return;
  if (attached_ && !warmed_up_) {
    {
      QMutexLocker lock(&mutex_);
      tracker_.reset();
    }
    last_fps_ = 0;
    last_worst_ms_ = 0;
    last_slow_frames_ = 0;
    warmed_up_ = true;
  }
  bool active = false;
  int fps = 0;
  int worst = 0;
  int slow = 0;
  {
    // 渲染线程正持有 mutex_ 写入换帧时间戳；窗口 121 个时间戳的拷贝级计算，
    // 锁竞争远小于 8.3ms（120Hz）帧预算。
    QMutexLocker lock(&mutex_);
    active = attached_ && tracker_.active(now);
    fps = tracker_.fps();
    worst = tracker_.worstMs();
    slow = tracker_.slowFrames();
  }
  const bool stall_recent = stall_at_us_ >= 0 && now - stall_at_us_ <= kStallRecentUs;
  if (fps > 0) {
    // 空闲重置后仍展示最近一次渲染会话的读数（徽章减淡），而不是只剩「—」。
    last_fps_ = fps;
    last_worst_ms_ = worst;
    last_slow_frames_ = slow;
  }
  const int shown_fps = fps > 0 ? fps : last_fps_;
  const int shown_worst = fps > 0 ? worst : last_worst_ms_;
  const int shown_slow = fps > 0 ? slow : last_slow_frames_;
  int state = 0;
  if (stall_recent) {
    // 真 GUI 阻塞由心跳独立检测（250ms 阈值）：无条件红，不受帧率读数影响。
    state = 3;
  } else if (shown_fps > 0) {
    if (shown_fps >= 60) {
      // P0-I：均值达标时，长帧只**提示**（黄），不判失败（红）。
      // 旧实现要求 worst<=20 && slow==0 才算绿，否则一路跌到 state 3，
      // 于是 120Hz 屏上单次 41.7ms 长帧（丢 5 个 vsync）就得到
      // 「116 FPS 却标红」——120 FPS、113 FPS 会标红，118 FPS 标粉。
      // 真卡顿仍由两条路径保住：① 心跳 stall_recent（上面，无条件红）
      // ② 持续低于 60fps（下面，state 3）。
      state = (shown_worst <= 20 && shown_slow == 0) ? 1 : 2;
    } else if (shown_fps >= 50 && shown_worst <= 34 && shown_slow <= 1) {
      state = 2;  // 单次 ~33ms 丢帧（均值可能暂时 59），不算持续跌破下限
    } else {
      state = 3;  // 持续低于 60fps 或更长的长帧：不达标
    }
  }
  QString label =
      shown_fps > 0 ? QStringLiteral("%1 FPS").arg(shown_fps) : QStringLiteral("—");
  if (stall_recent) label = QStringLiteral("STALL %1ms").arg(stall_ms_);

  if (fps == fps_ && worst == worst_ms_ && slow == slow_frames_ &&
      active == active_ && stall_recent == stall_recent_ && state == state_ &&
      label == label_) {
    return;
  }
  fps_ = fps;
  worst_ms_ = worst;
  slow_frames_ = slow;
  active_ = active;
  stall_recent_ = stall_recent;
  state_ = state;
  label_ = label;
  emit updated();
}

}  // namespace vocalis::app
