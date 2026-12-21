#include "app/desk_wave_item.h"
#include <QQuickWindow>
#include <QtMath>
#include <cmath>

namespace vocalis::app {
void DeskWaveItem::setModel(DeskWaveModel* model) {
  if (model_ == model) return;
  if (model_) disconnect(model_,nullptr,this,nullptr);
  model_ = model;
  if (model_) {
    connect(model_, &DeskWaveModel::editChanged, this, [this]{ polish(); });
    connect(model_, &DeskWaveModel::viewChanged, this, [this]{ if (!overview_) polish(); });
    connect(model_, &QObject::destroyed, this, [this]{ polish(); });
  }
  polish(); emit modelChanged();
}
void DeskWaveItem::setOverview(bool value) {
  if (overview_ == value) return;
  overview_ = value; polish(); emit modelChanged();
}
void DeskWaveItem::componentComplete() { WaveformItem::componentComplete(); polish(); }
void DeskWaveItem::geometryChange(const QRectF& current, const QRectF& previous) {
  WaveformItem::geometryChange(current, previous);
  if (current.width() != previous.width()) polish();
}
void DeskWaveItem::updatePolish() {
  const qreal pixelRatio = window() ? window()->effectiveDevicePixelRatio() : 1;
  displayPeakEnvelope(model_ ? model_->peaks(qCeil(width() * pixelRatio), overview_) : PeaksData{});
}
}  // namespace vocalis::app
