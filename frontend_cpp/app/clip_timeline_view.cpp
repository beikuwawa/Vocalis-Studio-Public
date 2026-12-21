#include "app/clip_timeline_view.h"

#include <algorithm>
#include <cmath>

namespace vocalis::app {

ClipTimelineView::ClipTimelineView(QObject* parent) : QObject(parent) {}

double ClipTimelineView::clampZoom(double px_per_ms) {
  if (!std::isfinite(px_per_ms) || px_per_ms <= 0.0) return kDefaultPxPerMs;
  return std::clamp(px_per_ms, kMinPxPerMs, kMaxPxPerMs);
}

double ClipTimelineView::fitZoom(double viewport_width, qint64 duration_ms) {
  // 不在这里夹到 [kMinPxPerMs, kMaxPxPerMs]：长素材的精确适应窗口比滚轮下限
  // 小两个数量级（23.7 分钟 ≈ 0.00075 px/ms），夹了就等于「永远看不全」。
  // 夹紧由 apply_zoom 用 effective_min_px_per_ms() 负责。
  const double usable = viewport_width - 2.0 * kPadding;
  if (usable <= 0.0 || duration_ms <= 0) return kDefaultPxPerMs;
  return usable / double(duration_ms);
}

double ClipTimelineView::contentWidthFor(double px_per_ms, qint64 duration_ms) {
  if (duration_ms <= 0) return 2.0 * kPadding;
  return 2.0 * kPadding + double(duration_ms) * std::max(px_per_ms, 0.0);
}

double ClipTimelineView::clampContentX(double content_x, double content_width,
                                       double viewport_width) {
  const double max_x = std::max(0.0, content_width - viewport_width);
  if (!std::isfinite(content_x)) return 0.0;
  return std::clamp(content_x, 0.0, max_x);
}

double ClipTimelineView::anchoredContentX(double content_x, double px_per_ms_before,
                                          double px_per_ms_after, double anchor_x,
                                          double viewport_width, qint64 duration_ms) {
  if (px_per_ms_before <= 0.0) return 0.0;
  const double ms_under_anchor = (content_x + anchor_x - kPadding) / px_per_ms_before;
  const double next = ms_under_anchor * px_per_ms_after + kPadding - anchor_x;
  return clampContentX(next, contentWidthFor(px_per_ms_after, duration_ms), viewport_width);
}

int ClipTimelineView::frameIndexFor(qint64 ms, qint64 duration_ms, int frames) {
  if (frames <= 0 || duration_ms <= 0) return 0;
  const double ratio = double(std::clamp<qint64>(ms, 0, duration_ms)) / double(duration_ms);
  const int index = int(std::floor(ratio * double(frames)));
  return std::clamp(index, 0, frames - 1);
}

void ClipTimelineView::set_duration_ms(qint64 value) {
  if (duration_ms_ == value) return;
  duration_ms_ = value;
  // 换素材＝重开视口：默认整条素材可见，而不是沿上一素材的缩放和滚动位置。
  px_per_ms_ = fitZoom(viewport_width_, duration_ms_);
  content_x_ = 0.0;
  emit viewportChanged();
}

void ClipTimelineView::set_viewport_width(double value) {
  if (!std::isfinite(value) || std::abs(viewport_width_ - value) < 0.5) return;
  const double before = viewport_width_;
  viewport_width_ = value;
  if (before <= 0.0) px_per_ms_ = fitZoom(viewport_width_, duration_ms_);
  content_x_ = clampContentX(content_x_, contentWidthFor(px_per_ms_, duration_ms_),
                             viewport_width_);
  emit viewportChanged();
}

void ClipTimelineView::set_px_per_ms(double value) {
  apply_zoom(clampZoom(value), viewport_width_ * 0.5);
}

double ClipTimelineView::effective_min_px_per_ms() const {
  const double exact = fitZoom(viewport_width_, duration_ms_);
  if (exact > 0.0 && exact < kMinPxPerMs) return exact;
  return kMinPxPerMs;
}

void ClipTimelineView::apply_zoom(double px_per_ms, double anchor_x) {
  const double before = px_per_ms_;
  const double floor_value = effective_min_px_per_ms();
  const double clamped = std::isfinite(px_per_ms) && px_per_ms > 0.0
                             ? std::clamp(px_per_ms, floor_value, kMaxPxPerMs)
                             : kDefaultPxPerMs;
  px_per_ms_ = clamped;
  content_x_ = anchoredContentX(content_x_, before, clamped, anchor_x, viewport_width_,
                                duration_ms_);
  emit viewportChanged();
}

double ClipTimelineView::xAt(qint64 ms) const {
  return kPadding + double(std::clamp<qint64>(ms, 0, duration_ms_)) * px_per_ms_ - content_x_;
}

qint64 ClipTimelineView::msAt(double view_x) const {
  if (duration_ms_ <= 0 || px_per_ms_ <= 0.0) return 0;
  const double ms = (view_x + content_x_ - kPadding) / px_per_ms_;
  if (!std::isfinite(ms)) return 0;
  return qint64(std::clamp(ms, 0.0, double(duration_ms_)));
}

void ClipTimelineView::zoomAt(double anchor_x, double factor) {
  if (!std::isfinite(factor) || factor <= 0.0) return;
  apply_zoom(px_per_ms_ * factor, anchor_x);
}

void ClipTimelineView::fitToWidth() {
  apply_zoom(fitZoom(viewport_width_, duration_ms_), kPadding);
}

void ClipTimelineView::panBy(double delta_x) {
  if (!std::isfinite(delta_x) || delta_x == 0.0) return;
  const double next = clampContentX(content_x_ + delta_x,
                                    contentWidthFor(px_per_ms_, duration_ms_),
                                    viewport_width_);
  if (std::abs(next - content_x_) < 1e-9) return;
  content_x_ = next;
  emit viewportChanged();
}

}  // namespace vocalis::app
