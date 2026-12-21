#pragma once
#include "app/desk_wave_model.h"
#include <QPointer>

namespace vocalis::app {
// Reuses the production item's hardware and software geometry paths. Only the
// indicated viewport is projected; moving the select handles/playhead never
// invalidates the envelope.
class DeskWaveItem : public WaveformItem {
  Q_OBJECT
  QML_NAMED_ELEMENT(DeskWaveItem)
  QML_ADDED_IN_VERSION(1, 0)
  Q_PROPERTY(DeskWaveModel* model READ model WRITE setModel NOTIFY modelChanged)
  Q_PROPERTY(bool overview READ overview WRITE setOverview NOTIFY modelChanged)
 public:
  using WaveformItem::WaveformItem;
  DeskWaveModel* model() const { return model_; }
  bool overview() const { return overview_; }
  void setModel(DeskWaveModel* model);
  void setOverview(bool value);
  void componentComplete() override;
  void updatePolish() override;
 signals:
  void modelChanged();
 protected:
  void geometryChange(const QRectF& current, const QRectF& previous) override;
 private:
  QPointer<DeskWaveModel> model_;
  bool overview_ = false;
};
}  // namespace vocalis::app
