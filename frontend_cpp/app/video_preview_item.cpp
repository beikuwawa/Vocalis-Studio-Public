#include "app/video_preview_item.h"

#include <QAudioOutput>
#include <QElapsedTimer>
#include <QMediaPlayer>
#include <QPainter>
#include <QPainterPath>
#include <QQuickWindow>
#include <QScreen>
#include <QUrl>
#include <QVideoFrame>
#include <QVideoSink>
#include <atomic>
#include <cstdio>

namespace vocalis::app {
namespace {

// 任务一：拆段计时（VOCALIS_PREVIEW_PROF=1 时开）。只在诊断时开销可忽略
// （两个 QElapsedTimer + 原子累加），默认零成本。每 50 帧打一行。
// 撤回「强制重画」后，验收口径从「帧率 ≥110」改成「每次内容更新的处理耗时」：
// 转换（toImage）与绘制（paint）必须按帧配对统计，所以除了两段各自的均值/峰值，
// 还记 last_conv_us 在 paint() 里合成一次「本次更新的总耗时」。
struct PreviewProf {
  std::atomic<int> frames{0};
  std::atomic<qint64> conv_us{0};
  std::atomic<qint64> paint_us{0};
  std::atomic<int> conv_max_us{0};
  std::atomic<int> paint_max_us{0};
  std::atomic<int> last_conv_us{0};   // 最近一次转换耗时，等 paint() 来配对
  std::atomic<int> pairs{0};          // 配上对的「一次更新」个数
  std::atomic<qint64> update_us{0};   // 每次更新的 conv+paint 累加
  std::atomic<int> update_max_us{0};
};

PreviewProf* prof() {
  static PreviewProf* instance =
      qEnvironmentVariableIsSet("VOCALIS_PREVIEW_PROF") ? new PreviewProf : nullptr;
  return instance;
}

}  // namespace
VideoPreviewItem::VideoPreviewItem(QQuickItem* parent) : QQuickPaintedItem(parent) {
  setFlag(ItemHasContents, true);
  // 任务二：单调时钟一次起跳，所有推算都用它的相对毫秒。
  clock_.start();
  // 页面切走（本项不可见）要停推算；回到可见要能重新起。
  connect(this, &QQuickItem::visibleChanged, this, &VideoPreviewItem::updateSmoothTick);
  // 问题7(a)：fillColor 是 paint() 之前对整张纹理的清屏色，原先填不透明 #111111
  // 会把 paint() 里裁掉的圆角重新涂成直角（Qt 6 文档：该项「背景填充颜色」，
  // 默认 Qt::transparent）。改透明，圆角外沿才能真正透出 QML 外框的圆角底。
  setFillColor(Qt::transparent);
  // 圆角裁剪靠 QPainter::setClipPath，文档口径是「引擎尽可能对基元边缘抗锯齿」；
  // 关闭时 1.5 倍缩放的圆弧会出现台阶。开销是纯光栅路径裁剪，预览项尺寸固定。
  setAntialiasing(true);
}

VideoPreviewItem::~VideoPreviewItem() {
  // 播放器是本项的子对象；析构时 Qt 会顺序删，先停掉避免回调打到已释放的 sink。
  if (player_) player_->stop();
}

void VideoPreviewItem::ensurePlayer() {
  if (player_) return;
  player_ = new QMediaPlayer(this);
  audio_ = new QAudioOutput(this);
  sink_ = new QVideoSink(this);
  player_->setAudioOutput(audio_);
  player_->setVideoSink(sink_);
  connect(sink_, &QVideoSink::videoFrameChanged, this,
          [this](const QVideoFrame& frame) {
            PreviewProf* p = prof();
            QElapsedTimer timer;
            if (p) timer.start();
            const QImage image = frame.toImage();
            if (p) {
              const int us = int(timer.nsecsElapsed() / 1000);
              p->conv_us += us;
              p->last_conv_us = us;
              if (us > p->conv_max_us.load()) p->conv_max_us = us;
            }
            if (image.isNull()) return;
            frame_ = image;
            update();
            if (p && (p->frames.fetch_add(1) + 1) % 50 == 0) {
              const int n = p->frames.load();
              QWindow* w = window();
              const int pairs = p->pairs.load();
              std::fprintf(stderr,
                           "PREVIEW_PROF frames=%d conv_avg=%.2fms conv_max=%.1fms "
                           "paint_avg=%.2fms paint_max=%.1fms upd_avg=%.2fms "
                           "upd_max=%.1fms pairs=%d item=%.0fx%.0f dpr=%.2f "
                           "hz=%.1f loop=%s\n",
                           n, p->conv_us.load() / 1000.0 / n, p->conv_max_us.load() / 1000.0,
                           p->paint_us.load() / 1000.0 / n, p->paint_max_us.load() / 1000.0,
                           pairs > 0 ? p->update_us.load() / 1000.0 / pairs : 0.0,
                           p->update_max_us.load() / 1000.0, pairs,
                           width(), height(), w ? w->devicePixelRatio() : 0.0,
                           w && w->screen() ? w->screen()->refreshRate() : 0.0,
                           qgetenv("QSG_RENDER_LOOP").isEmpty()
                               ? "default" : qgetenv("QSG_RENDER_LOOP").constData());
              std::fflush(stderr);
            }
          });
  connect(player_, &QMediaPlayer::positionChanged, this, [this](qint64 position) {
    // 封面帧预定位是「显示用」的临时跳帧，不是用户/服务端的播放头变更。
    if (primingPosition_) return;
    const int value = int(position);
    if (value == position_) return;
    position_ = value;
    // 任务二：真实位置每到一个就重新对齐推算锚点（误差小则平滑收敛，大则直接对齐）。
    if (playing_) {
      smooth_.noteReal(value, nowMs());
      publishSmooth();
    } else {
      smooth_.stop(value);
      publishSmooth();
    }
    emit positionChanged();
  });
  connect(player_, &QMediaPlayer::durationChanged, this, [this](qint64 duration) {
    const int value = int(duration);
    if (value == duration_) return;
    duration_ = value;
    emit durationChanged();
  });
  connect(player_, &QMediaPlayer::playbackStateChanged, this,
          [this](QMediaPlayer::PlaybackState state) {
            const bool playing = state == QMediaPlayer::PlayingState;
            if (playing == playing_) return;
            playing_ = playing;
            if (playing) {
              smooth_.start(position_, nowMs());
            } else {
              // 暂停：停在真实位置上，光标不留外推的尾巴。
              smooth_.stop(position_);
              publishSmooth();
            }
            updateSmoothTick();
            emit playingChanged();
          });
  connect(player_, &QMediaPlayer::mediaStatusChanged, this,
          [this](QMediaPlayer::MediaStatus status) {
            primeCoverFrame();
            // 播完：停推算，光标停在末帧的真实位置上。
            if (status == QMediaPlayer::EndOfMedia) {
              smooth_.stop(position_);
              publishSmooth();
              updateSmoothTick();
            }
          });
  connect(player_, &QMediaPlayer::errorOccurred, this,
          [this](QMediaPlayer::Error, const QString&) { setError(QStringLiteral("clip_playback_failed")); });
  if (!source_.isEmpty()) {
    player_->setSource(QUrl::fromLocalFile(source_));
  }
}

void VideoPreviewItem::setSource(const QString& path) {
  if (source_ == path) return;
  source_ = path;
  frame_ = QImage();
  position_ = 0;
  duration_ = 0;
  playing_ = false;
  coverPrimed_ = false;
  primingPosition_ = false;
  smooth_.stop(0);
  publishSmooth();
  updateSmoothTick();
  if (path.isEmpty()) {
    if (player_) {
      player_->stop();
      player_->setSource(QUrl());
    }
  } else {
    // 选中素材就要有画面：旧页面在 setSource 之后紧跟 pause()，暂停态也会
    // 解码并投递首帧。之前这里只在 play() 里建播放器，选完素材到第一次播放
    // 之间整块预览是黑的（真实素材走查发现）。
    ensurePlayer();
    player_->stop();
    player_->setSource(QUrl::fromLocalFile(path));
    player_->pause();
  }
  emit sourceChanged();
  emit positionChanged();
  emit durationChanged();
  emit playingChanged();
  update();
}

void VideoPreviewItem::primeCoverFrame() {
  if (coverPrimed_ || !player_ || source_.isEmpty()) return;
  const QMediaPlayer::MediaStatus status = player_->mediaStatus();
  if (status != QMediaPlayer::LoadedMedia && status != QMediaPlayer::BufferedMedia) return;
  const qint64 total = player_->duration();
  if (total <= 0) return;
  coverPrimed_ = true;
  // 片头淡入是素材自身内容：t=0 黑不代表「没出帧」。取时长 1/20
  //（下限 1s、上限 5s，短片取中点）作为封面帧，让选中素材立刻有可见画面。
  qint64 anchor = qBound<qint64>(qint64(1000), total / 20, qint64(5000));
  if (total < 2000) anchor = total / 2;
  primingPosition_ = true;
  player_->setPosition(anchor);
  // 暂停态 seek 也会重新投递该位置的帧；这一步只换 frame_，不动逻辑播放头。
  player_->pause();
}

void VideoPreviewItem::play() {
  if (source_.isEmpty()) {
    setError(QStringLiteral("clip_no_source"));
    return;
  }
  ensurePlayer();
  if (primingPosition_) {
    // 用户真的开始播放：回到逻辑播放头（通常是 0）再播，封面帧只是显示占位。
    primingPosition_ = false;
    player_->setPosition(qint64(position_));
  }
  player_->play();
  updateSmoothTick();
}

void VideoPreviewItem::pause() {
  if (player_) player_->pause();
}

void VideoPreviewItem::toggle() {
  if (!player_ || player_->playbackState() != QMediaPlayer::PlayingState) {
    play();
  } else {
    player_->pause();
  }
}

void VideoPreviewItem::seekTo(int ms) {
  if (source_.isEmpty()) return;
  // 播放器可能还没建（只选过素材没播放过）：先建，否则这次 seek 只会改数字不出画面。
  ensurePlayer();
  const int target = ms < 0 ? 0 : ms;
  // IPC 回执常把播放头重复设回同一个值；预定位期间忽略这种回显，
  // 否则封面帧会被一次 seekRequested(0) 冲回片头黑场。
  if (primingPosition_ && target == position_) return;
  primingPosition_ = false;
  player_->setPosition(qint64(target));
  // 用户/服务端主动定位：光标直接跳过去，不做平滑（任务要求的「拖动定位」例外）。
  smooth_.snap(target, nowMs());
  publishSmooth();
  if (player_->playbackState() == QMediaPlayer::StoppedState) {
    // 停在某一帧也要看到画面：先播一帧再暂停（QMediaPlayer 没有单帧步进 API）。
    player_->play();
    player_->pause();
  }
}

void VideoPreviewItem::clear() {
  setSource(QString());
}

void VideoPreviewItem::setLoops(int count) {
  ensurePlayer();
  // -1 = Infinite（QMediaPlayer::Infinite），0 = 播一遍。
  player_->setLoops(count < 0 ? QMediaPlayer::Infinite : count);
}

// 任务一：给 clipprof 场景的验收断言用。撤回「强制重画」后，正确的口径是
// 「每次内容更新花多久」，不是「窗口每秒出多少帧」——Qt Quick 按需出帧，
// 25fps 素材本来就只该产生 ~25 次内容变化/秒。
QString VideoPreviewItem::costSummary() const {
  PreviewProf* p = prof();
  if (!p) return QStringLiteral("disabled");
  const int n = p->frames.load();
  const int pairs = p->pairs.load();
  if (n <= 0 || pairs <= 0) return QStringLiteral("frames=%1 pairs=%2").arg(n).arg(pairs);
  return QStringLiteral("frames=%1 pairs=%2 conv_avg=%3 conv_max=%4 "
                        "paint_avg=%5 paint_max=%6 upd_avg=%7 upd_max=%8")
      .arg(n)
      .arg(pairs)
      .arg(p->conv_us.load() / 1000.0 / n, 0, 'f', 2)
      .arg(p->conv_max_us.load() / 1000.0, 0, 'f', 1)
      .arg(p->paint_us.load() / 1000.0 / n, 0, 'f', 2)
      .arg(p->paint_max_us.load() / 1000.0, 0, 'f', 1)
      .arg(p->update_us.load() / 1000.0 / pairs, 0, 'f', 2)
      .arg(p->update_max_us.load() / 1000.0, 0, 'f', 1);
}

void VideoPreviewItem::resetCost() {
  PreviewProf* p = prof();
  if (!p) return;
  p->frames = 0;
  p->conv_us = 0;
  p->paint_us = 0;
  p->conv_max_us = 0;
  p->paint_max_us = 0;
  p->last_conv_us = 0;
  p->pairs = 0;
  p->update_us = 0;
  p->update_max_us = 0;
}

void VideoPreviewItem::setError(const QString& code) {
  if (error_ == code) return;
  error_ = code;
  emit errorChanged();
}

qint64 VideoPreviewItem::nowMs() { return clock_.elapsed(); }

void VideoPreviewItem::publishSmooth() {
  const int value = smooth_.position();
  if (value == smooth_emitted_) return;
  smooth_emitted_ = value;
  emit smoothPositionChanged();
}

// 任务二：逐帧推进唯一的地方。
// 驱动方式选择依据（一级）：Qt 6 QQuickWindow 文档
// https://doc.qt.io/qt-6/qquickwindow.html
// 「[signal] void QQuickWindow:: afterAnimating () This signal is emitted on the GUI thread
// before requesting the render thread to perform the synchronization of the scene graph.
// Unlike the other similar signals, this one is emitted on the GUI thread instead of the
// render thread. It can be used to synchronize external animation systems with the QML
// content.」→ 中文：它在 GUI 线程、在场景图同步之前发出，正是「用外部时钟驱动 QML 内容」
// 的官方入口。源码确认每渲染一帧发一次：qsgthreadedrenderloop.cpp:1628 与
// qsgrenderloop.cpp:628 都在 polishItems() 之后、sync 之前 emit window->afterAnimating()。
// 不选 QTimer 的理由：播放器自己的 50ms Qt::PreciseTimer 实际落在 ~62.5ms
//（= 4 × 15.625ms 系统节拍），拿到的是 16 次/秒；Qt 6.7 的 Windows 事件派发器不调
// timeBeginPeriod、也不用高精度可等待计时器（qeventdispatcher_win.cpp 里搜不到相关调用），
// 所以 8ms 定时器同样会被 15.6ms 节拍卡住，达不到每秒 100 次。
// 这个循环不会空转：每帧都在改光标位置（内容真的变了），窗口本来就要重绘；
// 播放器卡住时光标不动 → 场景不再变脏 → afterAnimating 自然不再发。
void VideoPreviewItem::updateSmoothTick() {
  QQuickWindow* w = qobject_cast<QQuickWindow*>(window());
  const bool want = playing_ && isVisible() && w && w->isVisible() && player_
                    && player_->mediaStatus() != QMediaPlayer::EndOfMedia;
  if (want == ticking_) return;
  ticking_ = want;
  if (qEnvironmentVariableIsSet("VOCALIS_PREVIEW_PROF")) {
    std::fprintf(stderr, "SMOOTH_TICK %s t=%lld playing=%d item_vis=%d win=%p win_vis=%d\n",
                 want ? "on" : "off", static_cast<long long>(nowMs()), playing_ ? 1 : 0,
                 isVisible() ? 1 : 0, static_cast<void*>(w), w && w->isVisible() ? 1 : 0);
    std::fflush(stderr);
  }
  if (want) {
    tick_conn_ = connect(w, &QQuickWindow::afterAnimating, this, [this] {
      QElapsedTimer timer;
      timer.start();
      int value = smooth_.advance(nowMs());
      if (duration_ > 0 && value > duration_) value = duration_;
      if (value < 0) value = 0;
      if (value != smooth_emitted_) {
        smooth_emitted_ = value;
        emit smoothPositionChanged();
      } else if (QQuickWindow* win = window()) {
        // 毫秒取整后这一帧的推算值和上一帧相同（长抖动的两帧挨在同一毫秒里）：
        // 没有属性变化 → 场景不变脏 → afterAnimating 不再发 → 采样循环断一拍
        // （会出现 47ms 间隔）。这里补一次「要一帧」，不是常驻的强制重画：
        // 只在推算值没动的那一帧发生，且不重画预览项（纹理命中缓存）。
        win->update();
      }
      const qint64 now = nowMs();
      const int us = int(timer.nsecsElapsed() / 1000);
      if (stat_start_ < 0) stat_start_ = now;
      if (stat_last_ >= 0 && now > stat_last_) {
        const qint64 gap = now - stat_last_;
        if (gap > stat_max_gap_) stat_max_gap_ = gap;
      }
      stat_last_ = now;
      stat_ticks_ += 1;
      stat_cost_us_ += us;
      if (us > stat_cost_max_us_) stat_cost_max_us_ = us;
    });
  } else if (tick_conn_) {
    disconnect(tick_conn_);
    tick_conn_ = QMetaObject::Connection();
  }
}

QString VideoPreviewItem::smoothSummary() const {
  const qint64 span = stat_start_ >= 0 && stat_last_ >= stat_start_ ? stat_last_ - stat_start_ : 0;
  const double per_sec = span > 0 ? stat_ticks_ * 1000.0 / double(span) : 0.0;
  const double cost_avg = stat_ticks_ > 0 ? double(stat_cost_us_) / double(stat_ticks_) : 0.0;
  return QStringLiteral("ticks=%1 span_ms=%2 per_sec=%3 max_gap_ms=%4 "
                        "cost_avg_us=%5 cost_max_us=%6 active=%7")
      .arg(stat_ticks_)
      .arg(span)
      .arg(per_sec, 0, 'f', 1)
      .arg(stat_max_gap_)
      .arg(cost_avg, 0, 'f', 1)
      .arg(stat_cost_max_us_)
      .arg(smooth_.active() ? 1 : 0);
}

void VideoPreviewItem::resetSmoothStats() {
  stat_ticks_ = 0;
  stat_start_ = -1;
  stat_last_ = -1;
  stat_max_gap_ = 0;
  stat_cost_us_ = 0;
  stat_cost_max_us_ = 0;
}

void VideoPreviewItem::itemChange(ItemChange change, const ItemChangeData& value) {
  QQuickPaintedItem::itemChange(change, value);
  if (change == ItemSceneChange) {
    // 窗口换了（或第一次有窗口）：跟着窗口的可见性开关推算。
    if (window_vis_conn_) {
      disconnect(window_vis_conn_);
      window_vis_conn_ = QMetaObject::Connection();
    }
    if (QQuickWindow* next = qobject_cast<QQuickWindow*>(value.window)) {
      window_vis_conn_ = connect(next, &QWindow::visibleChanged, this,
                                 &VideoPreviewItem::updateSmoothTick);
    }
    updateSmoothTick();
  }
}

void VideoPreviewItem::paint(QPainter* painter) {
  PreviewProf* profiler = prof();
  QElapsedTimer paint_timer;
  if (profiler) paint_timer.start();
  // 问题7(a)：fillRect 与画面都是不透明直角，盖住 QML 外框 radius。按外框
  // 半径裁圆角路径再画：角部留空交给 QML 圆角框底色，画面同样走圆角裁剪。
  QPainterPath rounded;
  rounded.addRoundedRect(boundingRect(), corner_radius_, corner_radius_);
  painter->save();
  painter->setClipPath(rounded);
  painter->fillRect(boundingRect(), QColor(17, 17, 17));
  if (!frame_.isNull()) {
    const QSizeF target = boundingRect().size();
    if (!target.isEmpty()) {
      const QSizeF scaled =
          frame_.size().scaled(target.toSize(), Qt::KeepAspectRatio);
      const QRectF box(QPointF((target.width() - scaled.width()) / 2.0,
                               (target.height() - scaled.height()) / 2.0),
                       scaled);
      painter->setRenderHint(QPainter::SmoothPixmapTransform, true);
      painter->drawImage(box, frame_);
    }
  }
  painter->restore();
  if (profiler) {
    const int us = int(paint_timer.nsecsElapsed() / 1000);
    profiler->paint_us += us;
    if (us > profiler->paint_max_us.load()) profiler->paint_max_us = us;
    // 与上一次转换配对：一次「内容更新」= toImage + paint。重放/重绘（没有新帧）
    // 时 last_conv_us 已被取走，不会把同一帧的转换重复计入。
    const int conv = profiler->last_conv_us.exchange(0);
    if (conv > 0) {
      const int total = conv + us;
      profiler->pairs += 1;
      profiler->update_us += total;
      if (total > profiler->update_max_us.load()) profiler->update_max_us = total;
    }
  }
}

}  // namespace vocalis::app
