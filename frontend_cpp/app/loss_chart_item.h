// Values and coordinates are the original recorded training samples.
#pragma once

#include <QColor>
#include <QMutex>
#include <QQuickPaintedItem>
#include <QVariantList>
#include <QVector>
#include <QtQml/qqml.h>

namespace vocalis::app {

class LossChartItem : public QQuickPaintedItem {
  Q_OBJECT
  QML_NAMED_ELEMENT(LossChartItem)
  QML_ADDED_IN_VERSION(1, 0)
  Q_PROPERTY(QVariantList series READ series WRITE setSeries NOTIFY seriesChanged)
  Q_PROPERTY(QVariantList epochs READ epochs WRITE setEpochs NOTIFY coordinatesChanged)
  Q_PROPERTY(QVariantList steps READ steps WRITE setSteps NOTIFY coordinatesChanged)
  Q_PROPERTY(bool stepAxis READ stepAxis WRITE setStepAxis NOTIFY coordinatesChanged)
  Q_PROPERTY(QVariantList colors READ colors WRITE setColors NOTIFY styleChanged)
  Q_PROPERTY(QColor lineColor READ lineColor WRITE setLineColor NOTIFY styleChanged)
  Q_PROPERTY(QColor fillColor READ fillColor WRITE setFillColor NOTIFY styleChanged)
  Q_PROPERTY(QColor textColor READ textColor WRITE setTextColor NOTIFY styleChanged)
  Q_PROPERTY(QColor gridColor READ gridColor WRITE setGridColor NOTIFY styleChanged)
  Q_PROPERTY(QString axisLabel READ axisLabel WRITE setAxisLabel NOTIFY styleChanged)
  Q_PROPERTY(QString sampleLabel READ sampleLabel WRITE setSampleLabel NOTIFY styleChanged)
  Q_PROPERTY(QString hoverText READ hoverText NOTIFY hoverChanged)
  Q_PROPERTY(bool hasData READ hasData NOTIFY seriesChanged)

 public:
  explicit LossChartItem(QQuickItem* parent = nullptr);

  QVariantList series() const { return series_; }
  QVariantList epochs() const { return epochs_; }
  QVariantList steps() const { return steps_; }
  bool stepAxis() const { return step_axis_; }
  QVariantList colors() const { return colors_; }
  QColor lineColor() const { return line_color_; }
  QColor fillColor() const { return fill_color_; }
  QColor textColor() const { return text_color_; }
  QColor gridColor() const { return grid_color_; }
  QString axisLabel() const { return axis_label_; }
  QString sampleLabel() const { return sample_label_; }
  QString hoverText() const { return hover_text_; }
  bool hasData() const { return has_data_; }

  void setSeries(const QVariantList& series);
  void setEpochs(const QVariantList& epochs);
  void setSteps(const QVariantList& steps);
  void setStepAxis(bool enabled);
  void setColors(const QVariantList& colors);
  void setLineColor(const QColor& color);
  void setFillColor(const QColor& color);
  void setTextColor(const QColor& color);
  void setGridColor(const QColor& color);
  void setAxisLabel(const QString& text);
  void setSampleLabel(const QString& text);

  void paint(QPainter* painter) override;

 signals:
  void seriesChanged();
  void coordinatesChanged();
  void styleChanged();
  void hoverChanged();

 protected:
  void hoverMoveEvent(QHoverEvent* event) override;
  void hoverLeaveEvent(QHoverEvent* event) override;
  void mousePressEvent(QMouseEvent* event) override;
  void keyPressEvent(QKeyEvent* event) override;
  void focusInEvent(QFocusEvent* event) override;
  void focusOutEvent(QFocusEvent* event) override;

 private:
  QRectF plotRect() const;
  void setHoverIndex(int index);
  int nearestEpoch(qreal x) const;
  QVariantList series_;
  QVariantList epochs_, steps_;
  QVariantList colors_;
  struct Row {
    QString label;
    QVector<qreal> points;
    QColor color;
  };
  QVector<Row> rows_;
  qreal low_ = 0, high_ = 1, left_margin_ = 43;
  int sample_count_ = 0;
  bool has_data_ = false;
  bool step_axis_ = false;
  int hover_index_ = -1;
  QString hover_text_;
  mutable QMutex mutex_;
  QColor line_color_ = QColor("#E77926");
  QColor fill_color_ = QColor("#E77926");
  QColor text_color_ = QColor("#695F54");
  QColor grid_color_ = QColor("#E6E0D7");
  QString axis_label_;
  QString sample_label_;
};

}  // namespace vocalis::app
