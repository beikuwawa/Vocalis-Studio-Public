#pragma once

#include <QObject>
#include <QPointer>
#include <QQuickItem>
#include <QQuickWindow>
#include <QtQml/qqmlregistration.h>
#include <memory>

namespace vocalis::app {

struct DeskBackdropScene;

class DeskGlassHost : public QObject {
  Q_OBJECT
  QML_NAMED_ELEMENT(DeskGlassHost)
  QML_ADDED_IN_VERSION(1, 0)
  Q_PROPERTY(QQuickWindow *window READ window WRITE setWindow NOTIFY windowChanged)
  Q_PROPERTY(QQuickItem *outlineItem READ outlineItem WRITE setOutlineItem NOTIFY outlineItemChanged)
  Q_PROPERTY(qreal cornerRadius READ cornerRadius CONSTANT)
  Q_PROPERTY(bool nativeBackdropActive READ nativeBackdropActive NOTIFY nativeBackdropActiveChanged)

 public:
  explicit DeskGlassHost(QObject *parent = nullptr);
  ~DeskGlassHost() override;
  QQuickWindow *window() const { return window_.data(); }
  void setWindow(QQuickWindow *window);
  QQuickItem *outlineItem() const { return outlineItem_.data(); }
  void setOutlineItem(QQuickItem *item);
  qreal cornerRadius() const { return 24; }
  Q_INVOKABLE void prepareToShow();
  bool nativeBackdropActive() const { return backdropActive_; }

 signals:
  void windowChanged();
  void outlineItemChanged();
  void nativeBackdropActiveChanged();

 protected:
  bool eventFilter(QObject *watched, QEvent *event) override;

 private:
  void scheduleApply();
  void apply();
  void detach();
  void setBackdropActive(bool active);
  void applyOutline();
  void invalidateOutline() { outlineDirty_ = true; }
  QPointer<QQuickWindow> window_;
  QPointer<QQuickItem> outlineItem_;
  QMetaObject::Connection destroyedConnection_;
  QMetaObject::Connection frameConnection_;
  WId clippedWindow_ = 0;
  QRect lastBounds_;
  int lastDiameter_ = -1;
  qreal lastOpacity_ = -1.0;
  std::unique_ptr<DeskBackdropScene> scene_;
  bool outlineDirty_ = true;
  WId styledWindow_ = 0;
  bool applyPending_ = false;
  bool backdropActive_ = false;
};

}  // namespace vocalis::app
