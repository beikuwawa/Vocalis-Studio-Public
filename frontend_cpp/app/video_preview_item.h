// 视频预览（2026-11-04）：QMediaPlayer + QVideoSink 自绘，不依赖 QML 的 QtMultimedia 插件。
//
// 为什么不用 QML `MediaPlayer + VideoOutput`：本机部署里那个 QML 插件加载失败会让整个
// 工具台页静默不创建（实测：`classicClipButton` 全找不到、页面空白、还没有 qml 警告）。
// C++ 侧的 QtMultimedia 一直是可用的（播放器早就在用），所以把解码结果画在自绘项里，
// 既满足「禁止 QVideoWidget / 独立窗口」，也不把页面稳定性绑在 QML 插件上。
//
// 惰性构造：QMediaPlayer 冷启动几百毫秒，没选素材之前不付这笔税。
#pragma once

#include <QElapsedTimer>
#include <QImage>
#include <QQuickPaintedItem>
#include <QString>
#include <QtQml/qqmlregistration.h>

#include "app/playhead_smoother.h"

class QAudioOutput;
class QMediaPlayer;
class QVideoSink;

namespace vocalis::app {

class VideoPreviewItem : public QQuickPaintedItem {
  Q_OBJECT
  QML_NAMED_ELEMENT(VideoPreviewItem)
  QML_ADDED_IN_VERSION(1, 0)

  Q_PROPERTY(QString source READ source WRITE setSource NOTIFY sourceChanged)
  Q_PROPERTY(int positionMs READ positionMs NOTIFY positionChanged)
  Q_PROPERTY(int durationMs READ durationMs NOTIFY durationChanged)
  Q_PROPERTY(bool playing READ playing NOTIFY playingChanged)
  Q_PROPERTY(QString errorCode READ errorCode NOTIFY errorChanged)
  // 任务二：逐帧推算出来的「显示用」播放头。只许画光标，剪切/分段/导出仍用
  // positionMs / Shell.clip.playheadMs。单独的信号，不掺进 timelineChanged。
  Q_PROPERTY(int smoothPositionMs READ smoothPositionMs NOTIFY smoothPositionChanged)
  Q_PROPERTY(qreal cornerRadius READ cornerRadius WRITE setCornerRadius NOTIFY cornerRadiusChanged)

 public:
  explicit VideoPreviewItem(QQuickItem* parent = nullptr);
  ~VideoPreviewItem() override;

  void paint(QPainter* painter) override;
  void itemChange(ItemChange change, const ItemChangeData& value) override;

  qreal cornerRadius() const { return corner_radius_; }
  void setCornerRadius(qreal r) {
    if (corner_radius_ == r) return;
    corner_radius_ = r;
    emit cornerRadiusChanged();
    update();
  }

  QString source() const { return source_; }
  int positionMs() const { return position_; }
  int smoothPositionMs() const { return smooth_.position(); }
  int durationMs() const { return duration_; }
  bool playing() const { return playing_; }
  QString errorCode() const { return error_; }

  void setSource(const QString& path);

  Q_INVOKABLE void play();
  Q_INVOKABLE void pause();
  Q_INVOKABLE void toggle();
  Q_INVOKABLE void seekTo(int ms);
  Q_INVOKABLE void clear();
  // 任务B 验收用：短片（60 帧）要在同一次播放里连续采样，允许场景开循环。
  Q_INVOKABLE void setLoops(int count);
  // 任务一：把「每次内容更新的处理耗时」（toImage + paint）快照给场景断言用。
  // 格式 `frames=N conv_avg=..ms conv_max=..ms paint_avg=..ms paint_max=..ms`。
  Q_INVOKABLE QString costSummary() const;
  // 起播后 1 秒清零：稳态统计不该含「seek 后重新解码」的第一帧固有尖峰。
  Q_INVOKABLE void resetCost();
  // 任务二验收：每秒更新次数 / 最大间隔 / 每帧光标开销。格式
  // `ticks=.. span_ms=.. per_sec=.. max_gap_ms=.. cost_avg_us=.. cost_max_us=..`。
  Q_INVOKABLE QString smoothSummary() const;
  Q_INVOKABLE void resetSmoothStats();

 signals:
  void sourceChanged();
  void positionChanged();
  void durationChanged();
  void playingChanged();
  void errorChanged();
  void cornerRadiusChanged();
  void smoothPositionChanged();

 private:
  void ensurePlayer();
  void primeCoverFrame();
  void setError(const QString& code);
  // 任务二：按「在播放 + 本项可见 + 窗口可见 + 未播完」开关逐帧推进。
  void updateSmoothTick();
  void publishSmooth();
  qint64 nowMs();

  QMediaPlayer* player_ = nullptr;
  QAudioOutput* audio_ = nullptr;
  QVideoSink* sink_ = nullptr;
  QImage frame_;
  QString source_;
  QString error_;
  int position_ = 0;
  int duration_ = 0;
  bool playing_ = false;
  qreal corner_radius_ = 10.0;
  // 素材常有片头淡入黑场（实测 t=0 亮度 0~2、t=5s 亮度 100~209）。
  // 选中素材后定位到封面帧解码，但把「逻辑播放头」留在服务端回执值：
  // primingPosition_ 期间的 positionChanged 不对外发，避免污染 IPC 时间轴状态。
  bool coverPrimed_ = false;
  bool primingPosition_ = false;
  // 逐帧推算（任务二）：时钟单调，tick 由 QQuickWindow::afterAnimating 驱动。
  PlayheadSmoother smooth_;
  QElapsedTimer clock_;
  QMetaObject::Connection tick_conn_;
  QMetaObject::Connection window_vis_conn_;
  bool ticking_ = false;
  int smooth_emitted_ = -1;
  // 验收统计（resetSmoothStats 清零）
  qint64 stat_ticks_ = 0;
  qint64 stat_start_ = -1;
  qint64 stat_last_ = -1;
  qint64 stat_max_gap_ = 0;
  qint64 stat_cost_us_ = 0;
  int stat_cost_max_us_ = 0;
};

}  // namespace vocalis::app
