// 时间轴视口状态（任务 D · M4 第一批）：缩放、平移、像素↔毫秒换算。
//
// 只管显示：pxPerMs / contentX 都不进段模型、不发服务端，段边界仍由服务侧
// `ClipTimelineModel` 权威持有。算术全部在这里，QML 只把几何绑到 xAt()。
#pragma once

#include <QObject>
#include <QtGlobal>

namespace vocalis::app {

class ClipTimelineView : public QObject {
  Q_OBJECT
  Q_PROPERTY(qint64 durationMs READ duration_ms WRITE set_duration_ms NOTIFY viewportChanged)
  Q_PROPERTY(double viewportWidth READ viewport_width WRITE set_viewport_width NOTIFY viewportChanged)
  Q_PROPERTY(double pxPerMs READ px_per_ms WRITE set_px_per_ms NOTIFY viewportChanged)
  Q_PROPERTY(double contentX READ content_x NOTIFY viewportChanged)
  Q_PROPERTY(double contentWidth READ content_width NOTIFY viewportChanged)
  Q_PROPERTY(double minPxPerMs READ min_px_per_ms CONSTANT)
  Q_PROPERTY(double maxPxPerMs READ max_px_per_ms CONSTANT)
  Q_PROPERTY(double padding READ padding CONSTANT)
  // 一格滚轮的倍率：由 QML 读回，免得 1.15 这个数在两处各写一遍。
  Q_PROPERTY(double zoomStep READ zoom_step CONSTANT)

 public:
  // 缩放档位：kMinPxPerMs 是「滚轮能缩到多小」的默认下限。但真实长素材
  // （23.7 分钟实测）的精确适应窗口是 0.00075 px/ms，比它小两个数量级——
  // 若死守 0.02，「适应窗口」永远够不着整条素材。所以实际下限取
  // min(kMinPxPerMs, 精确 fit)，见 effective_min_px_per_ms()。
  static constexpr double kPadding = 2.0;
  static constexpr double kDefaultPxPerMs = 0.2;
  static constexpr double kMinPxPerMs = 0.02;
  static constexpr double kMaxPxPerMs = 4.0;
  // 一格滚轮的缩放倍率。
  static constexpr double kZoomStep = 1.15;

  explicit ClipTimelineView(QObject* parent = nullptr);

  // ---- 纯函数：单测直接调，不依赖 QObject 状态 ----
  static double clampZoom(double px_per_ms);
  static double fitZoom(double viewport_width, qint64 duration_ms);
  static double contentWidthFor(double px_per_ms, qint64 duration_ms);
  static double clampContentX(double content_x, double content_width, double viewport_width);
  // 缩放后保持鼠标下的时刻不动：ms = (contentX + anchorX - padding) / pxPerMs 前后相等。
  static double anchoredContentX(double content_x, double px_per_ms_before,
                                 double px_per_ms_after, double anchor_x, double viewport_width,
                                 qint64 duration_ms);
  static int frameIndexFor(qint64 ms, qint64 duration_ms, int frames);

  qint64 duration_ms() const { return duration_ms_; }
  double viewport_width() const { return viewport_width_; }
  double px_per_ms() const { return px_per_ms_; }
  // 当前视口的真实缩放下限：短素材＝kMinPxPerMs，长素材＝精确 fit（保证能看全）。
  double effective_min_px_per_ms() const;
  double content_x() const { return content_x_; }
  double content_width() const { return contentWidthFor(px_per_ms_, duration_ms_); }
  double min_px_per_ms() const { return kMinPxPerMs; }
  double max_px_per_ms() const { return kMaxPxPerMs; }
  double padding() const { return kPadding; }
  double zoom_step() const { return kZoomStep; }

  void set_duration_ms(qint64 value);
  void set_viewport_width(double value);
  void set_px_per_ms(double value);

  // 视口像素 ↔ 毫秒：段块、播放头、命中判定都走这两个入口，QML 不再自己算比例。
  Q_INVOKABLE double xAt(qint64 ms) const;
  Q_INVOKABLE qint64 msAt(double view_x) const;

  Q_INVOKABLE void zoomAt(double anchor_x, double factor);
  Q_INVOKABLE void fitToWidth();
  Q_INVOKABLE void panBy(double delta_x);

 signals:
  void viewportChanged();

 private:
  void apply_zoom(double px_per_ms, double anchor_x);

  qint64 duration_ms_ = 0;
  double viewport_width_ = 0.0;
  double px_per_ms_ = kDefaultPxPerMs;
  double content_x_ = 0.0;
};

}  // namespace vocalis::app
