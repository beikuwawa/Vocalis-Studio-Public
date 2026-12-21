#include "app/loss_chart_item.h"

#include <QLinearGradient>
#include <QGuiApplication>
#include <QHoverEvent>
#include <QKeyEvent>
#include <QMouseEvent>
#include <QFontMetricsF>
#include <QPainter>
#include <QPainterPath>
#include <QMutexLocker>
#include <QtGlobal>
#include <limits>

namespace vocalis::app {

static QFont axisFont() {
  QFont font = QGuiApplication::font();
  font.setPixelSize(10);
  return font;
}

LossChartItem::LossChartItem(QQuickItem* parent) : QQuickPaintedItem(parent) {
  setAntialiasing(true);
  setPerformanceHint(QQuickPaintedItem::FastFBOResizing, true);
  setAcceptHoverEvents(true);
  setAcceptedMouseButtons(Qt::LeftButton);
  setActiveFocusOnTab(true);
}

void LossChartItem::setSeries(const QVariantList& series) {
  {
    QMutexLocker lock(&mutex_);
    if (series_ == series) return;
    series_ = series;
    low_ = high_ = 0;
    rows_.clear();
    sample_count_ = 0;
    has_data_ = !series.isEmpty();
    hover_index_ = -1;
    hover_text_.clear();
    for (const QVariant& raw : series_) {
      const QVariantMap entry = raw.toMap();
      Row row;
      row.label = entry.value(QStringLiteral("label"), entry.value(QStringLiteral("name"))).toString();
      for (const QVariant& value : entry.value(QStringLiteral("values")).toList()) {
        const qreal point = value.isNull() ? qQNaN() : value.toDouble();
        row.points.push_back(point);
        if (qIsFinite(point)) {
          low_ = qMin(low_, point);
          high_ = qMax(high_, point);
        }
      }
      sample_count_ = qMax(sample_count_, static_cast<int>(row.points.size()));
      has_data_ = has_data_ && row.points.size() >= 1;
      rows_.push_back(row);
    }
    high_ += high_ > low_ ? (high_ - low_) * 0.05 : 1.;
    const QFontMetricsF metrics(axisFont());
    left_margin_ = 43;
    for (int tick = 0; tick <= 4; ++tick) {
      const auto label = QString::number(low_ + (high_ - low_) * tick / 4, 'g', 3);
      left_margin_ = qMax(left_margin_, metrics.horizontalAdvance(label) + 10);
    }
    for (int i = 0; i < rows_.size(); ++i) {
      rows_[i].color = i < colors_.size() ? colors_.at(i).value<QColor>() : line_color_;
      has_data_ = has_data_ && rows_[i].points.size() == sample_count_;
    }
    has_data_ = has_data_ && (step_axis_ ? steps_ : epochs_).size() == sample_count_;
  }
  update();
  emit seriesChanged();
  emit hoverChanged();
}

void LossChartItem::setEpochs(const QVariantList& epochs) {
  {
    QMutexLocker lock(&mutex_);
    if (epochs_ == epochs) return;
    epochs_ = epochs;
    has_data_ = !rows_.isEmpty() && sample_count_ > 0 && (step_axis_ ? steps_ : epochs_).size() == sample_count_;
    for (const Row& row : rows_) has_data_ = has_data_ && row.points.size() == sample_count_;
    hover_index_ = -1;
    hover_text_.clear();
  }
  update();
  emit coordinatesChanged();
  emit seriesChanged();
  emit hoverChanged();
}

void LossChartItem::setSteps(const QVariantList& steps) {
  {
    QMutexLocker lock(&mutex_);
    if (steps_ == steps) return;
    steps_ = steps;
    has_data_ = !rows_.isEmpty() && sample_count_ > 0 && (step_axis_ ? steps_ : epochs_).size() == sample_count_;
    for (const Row& row : rows_) has_data_ = has_data_ && row.points.size() == sample_count_;
  }
  setHoverIndex(-1);
  update();
  emit seriesChanged();
  emit coordinatesChanged();
}

void LossChartItem::setStepAxis(bool enabled) {
  {
    QMutexLocker lock(&mutex_);
    if (step_axis_ == enabled) return;
    step_axis_ = enabled;
    has_data_ = !rows_.isEmpty() && sample_count_ > 0 && (step_axis_ ? steps_ : epochs_).size() == sample_count_;
    for (const Row& row : rows_) has_data_ = has_data_ && row.points.size() == sample_count_;
  }
  setHoverIndex(-1);
  update();
  emit seriesChanged();
  emit coordinatesChanged();
}

void LossChartItem::setColors(const QVariantList& colors) {
  {
    QMutexLocker lock(&mutex_);
    if (colors_ == colors) return;
    colors_ = colors;
    for (int i = 0; i < rows_.size(); ++i) {
      rows_[i].color = i < colors_.size() ? colors_.at(i).value<QColor>() : line_color_;
    }
  }
  update();
  emit styleChanged();
}

void LossChartItem::setLineColor(const QColor& color) {
  {
    QMutexLocker lock(&mutex_);
    if (line_color_ == color) return;
    line_color_ = color;
    for (int i = 0; i < rows_.size(); ++i) {
      if (i >= colors_.size()) rows_[i].color = color;
    }
  }
  update();
  emit styleChanged();
}

void LossChartItem::setFillColor(const QColor& color) {
  {
    QMutexLocker lock(&mutex_);
    if (fill_color_ == color) return;
    fill_color_ = color;
  }
  update();
  emit styleChanged();
}

void LossChartItem::setTextColor(const QColor& color) {
  {
    QMutexLocker lock(&mutex_);
    if (text_color_ == color) return;
    text_color_ = color;
  }
  update();
  emit styleChanged();
}

void LossChartItem::setGridColor(const QColor& color) {
  {
    QMutexLocker lock(&mutex_);
    if (grid_color_ == color) return;
    grid_color_ = color;
  }
  update();
  emit styleChanged();
}

void LossChartItem::setAxisLabel(const QString& text) {
  {
    QMutexLocker lock(&mutex_);
    if (axis_label_ == text) return;
    axis_label_ = text;
  }
  update();
  emit styleChanged();
}

void LossChartItem::setSampleLabel(const QString& text) {
  {
    QMutexLocker lock(&mutex_);
    if (sample_label_ == text) return;
    sample_label_ = text;
  }
  setHoverIndex(-1);
  emit styleChanged();
}

QRectF LossChartItem::plotRect() const {
  return boundingRect().adjusted(left_margin_, 18, -13, -32);
}

void LossChartItem::setHoverIndex(int index) {
  {
    QMutexLocker lock(&mutex_);
    index = has_data_ && index >= 0 ? qMin(index, sample_count_ - 1) : -1;
    if (hover_index_ == index) return;
    hover_index_ = index;
    hover_text_.clear();
    if (index >= 0) {
      const QVariantList& coordinates = step_axis_ ? steps_ : epochs_;
      QStringList lines{QStringLiteral("%1 %2").arg(sample_label_).arg(coordinates.at(index).toLongLong())};
      if (step_axis_ && index < epochs_.size() && !epochs_.at(index).isNull())
        lines << QStringLiteral("Epoch %1").arg(epochs_.at(index).toInt());
      if (!step_axis_ && index < steps_.size() && !steps_.at(index).isNull())
        lines << QStringLiteral("Step %1").arg(steps_.at(index).toLongLong());
      for (const Row& row : rows_) {
        if (index < row.points.size() && qIsFinite(row.points.at(index)))
          lines << QStringLiteral("%1: %2").arg(row.label, QString::number(row.points.at(index), 'g', 15));
      }
      hover_text_ = lines.join(QLatin1Char('\n'));
    }
  }
  update();
  emit hoverChanged();
}

int LossChartItem::nearestEpoch(qreal position) const {
  const QRectF area = plotRect();
  const QVariantList& coordinates = step_axis_ ? steps_ : epochs_;
  const qreal first = coordinates.first().toDouble(), last = coordinates.last().toDouble();
  int selected = 0;
  qreal distance = std::numeric_limits<qreal>::max();
  for (int index = 0; index < coordinates.size(); ++index) {
    const qreal x = first == last ? area.center().x()
        : area.left() + area.width() * (coordinates.at(index).toDouble() - first) / (last - first);
    if (qAbs(position - x) < distance) { distance = qAbs(position - x); selected = index; }
  }
  return selected;
}

void LossChartItem::hoverMoveEvent(QHoverEvent* event) {
  const QRectF area = plotRect();
  if (!has_data_ || !area.contains(event->position())) {
    setHoverIndex(-1);
    return;
  }
  setHoverIndex(nearestEpoch(event->position().x()));
}

void LossChartItem::hoverLeaveEvent(QHoverEvent* event) {
  setHoverIndex(-1);
  QQuickPaintedItem::hoverLeaveEvent(event);
}

void LossChartItem::mousePressEvent(QMouseEvent* event) {
  forceActiveFocus(Qt::MouseFocusReason);
  const QRectF area = plotRect();
  if (has_data_ && area.contains(event->position()))
    setHoverIndex(nearestEpoch(event->position().x()));
  event->accept();
}

void LossChartItem::keyPressEvent(QKeyEvent* event) {
  if (!has_data_) {
    QQuickPaintedItem::keyPressEvent(event);
    return;
  }
  int index = hover_index_ < 0 ? sample_count_ - 1 : hover_index_;
  switch (event->key()) {
    case Qt::Key_Left: index = qMax(0, index - 1); break;
    case Qt::Key_Right: index = qMin(sample_count_ - 1, index + 1); break;
    case Qt::Key_Home: index = 0; break;
    case Qt::Key_End: index = sample_count_ - 1; break;
    case Qt::Key_Escape: index = -1; break;
    default: QQuickPaintedItem::keyPressEvent(event); return;
  }
  setHoverIndex(index);
  event->accept();
}

void LossChartItem::focusOutEvent(QFocusEvent* event) {
  setHoverIndex(-1);
  update();
  QQuickPaintedItem::focusOutEvent(event);
}

void LossChartItem::focusInEvent(QFocusEvent* event) {
  update();
  QQuickPaintedItem::focusInEvent(event);
}

void LossChartItem::paint(QPainter* painter) {
  QVector<Row> rows;
  QColor fill_color, text_color, grid_color;
  QString axis_label, hover_text;
  int sample_count, hover_index;
  qreal low, high;
  QRectF bounds;
  QVariantList epochs;
  {
    QMutexLocker lock(&mutex_);
    if (!has_data_) return;
    rows = rows_;
    low = low_;
    high = high_;
    bounds = plotRect();
    fill_color = fill_color_;
    text_color = text_color_;
    grid_color = grid_color_;
    axis_label = axis_label_;
    sample_count = sample_count_;
    hover_index = hover_index_;
    hover_text = hover_text_;
    epochs = step_axis_ ? steps_ : epochs_;
  }
  if (bounds.width() <= 1 || bounds.height() <= 1) return;

  const qreal first_epoch = epochs.first().toDouble(), last_epoch = epochs.last().toDouble();
  const auto x = [&](int index) {
    return first_epoch == last_epoch ? bounds.center().x()
        : bounds.left() + bounds.width() * (epochs.at(index).toDouble() - first_epoch) / (last_epoch - first_epoch);
  };
  const auto y = [&](qreal value) { return bounds.bottom() - (value - low) * bounds.height() / (high - low); };
  auto font = axisFont();
  painter->setFont(font);
  painter->setRenderHint(QPainter::Antialiasing, true);
  for (int tick = 0; tick <= 4; ++tick) {
    const qreal value = low + (high - low) * tick / 4;
    const qreal py = y(value);
    painter->setPen(grid_color);
    painter->drawLine(QPointF(bounds.left(), py), QPointF(bounds.right(), py));
    painter->setPen(text_color);
    painter->drawText(QRectF(0, py - 7, bounds.left() - 7, 14), Qt::AlignRight | Qt::AlignVCenter,
                      QString::number(value, 'g', 3));
  }
  const int divisions = qMax(1, qMin(sample_count - 1, bounds.width() < 330 ? 3 : 5));
  for (int tick = 0; tick <= divisions; ++tick) {
    if (sample_count == 1 && tick > 0) break;
    const int index = qRound(static_cast<qreal>(sample_count - 1) * tick / divisions);
    painter->setPen(text_color);
    painter->drawText(QRectF(x(index) - 20, bounds.bottom() + 3, 40, 13), Qt::AlignCenter,
                      QString::number(epochs.at(index).toLongLong()));
  }
  painter->drawText(QRectF(bounds.left(), 0, bounds.width(), 15), Qt::AlignLeft | Qt::AlignVCenter,
                    QStringLiteral("Loss"));
  painter->drawText(QRectF(bounds.left(), height() - 14, bounds.width(), 14), Qt::AlignCenter, axis_label);

  for (int series_index = 0; series_index < rows.size(); ++series_index) {
    const Row& row = rows.at(series_index);
    const QColor color = row.color.isValid() ? row.color : QColor(QStringLiteral("#E77926"));
    QPainterPath line;
    const int count = row.points.size();
    bool firstPoint = true;
    for (int i = 0; i < count; ++i) {
      if (!qIsFinite(row.points.at(i))) continue;
      if (firstPoint) {
        line.moveTo(x(i), y(row.points.at(i)));
        firstPoint = false;
      } else {
        line.lineTo(x(i), y(row.points.at(i)));
      }
    }

    if (rows.size() == 1 && count > 1) {
      QPainterPath area(line);
      area.lineTo(bounds.right(), bounds.bottom());
      area.lineTo(bounds.left(), bounds.bottom());
      area.closeSubpath();
      QLinearGradient gradient(bounds.topLeft(), bounds.bottomLeft());
      QColor top = fill_color.isValid() ? fill_color : color;
      top.setAlpha(36);
      QColor bottom = top;
      bottom.setAlpha(0);
      gradient.setColorAt(0.0, top);
      gradient.setColorAt(1.0, bottom);
      painter->fillPath(area, gradient);
    }

    QPen pen(color, 2.0);
    if (series_index == 1) pen.setDashPattern({3.0, 2.0});
    pen.setCapStyle(Qt::RoundCap);
    pen.setJoinStyle(Qt::RoundJoin);
    painter->setPen(pen);
    painter->setBrush(Qt::NoBrush);
    painter->drawPath(line);

    painter->setPen(Qt::NoPen);
    painter->setBrush(color);
    for (int i = 0; i < count; ++i)
      if (qIsFinite(row.points.at(i)))
        painter->drawEllipse(QPointF(x(i), y(row.points.at(i))), 2.5, 2.5);
  }

  if (hover_index >= 0) {
    const qreal px = x(hover_index);
    painter->setPen(QPen(text_color, 1.0, Qt::DashLine));
    painter->drawLine(QPointF(px, bounds.top()), QPointF(px, bounds.bottom()));
    for (const Row& row : rows) {
      if (hover_index >= row.points.size() || !qIsFinite(row.points.at(hover_index))) continue;
      painter->setPen(QPen(Qt::white, 1.5));
      painter->setBrush(row.color);
      painter->drawEllipse(QPointF(px, y(row.points.at(hover_index))), 3.5, 3.5);
    }
    font.setPixelSize(11);
    painter->setFont(font);
    const QFontMetricsF metrics(font);
    const QStringList lines = hover_text.split(QLatin1Char('\n'));
    qreal text_width = 0;
    for (const QString& line : lines) text_width = qMax(text_width, metrics.horizontalAdvance(line));
    const qreal tip_width = qMin(text_width + 18, width() - 8);
    const QRectF tip(qBound(4.0, px + 10, width() - tip_width - 4), bounds.top() + 4,
                     tip_width, metrics.height() * lines.size() + 12);
    painter->setPen(QPen(grid_color, 1.0));
    painter->setBrush(QColor(QStringLiteral("#FFFEFC")));
    painter->drawRoundedRect(tip, 6, 6);
    painter->setPen(text_color);
    painter->drawText(tip.adjusted(9, 6, -9, -6), Qt::AlignLeft | Qt::AlignTop, hover_text);
  }
  if (hasActiveFocus()) {
    painter->setPen(QPen(rows.first().color, 1.0));
    painter->setBrush(Qt::NoBrush);
    painter->drawRoundedRect(boundingRect().adjusted(0.5, 0.5, -0.5, -0.5), 6, 6);
  }
}

}  // namespace vocalis::app
