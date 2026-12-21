#pragma once

#include <QPointer>
#include <QQuickItem>
#include <QtQml/qqml.h>
#include <memory>

namespace vocalis::app {
struct WaveRelease;

// The Remix project table reads only Vocalis descriptors, never the editor's
// lastFolder. v1 can remember a folder before it has parsed a Bank.
class WaveProjectStore : public QObject {
  Q_OBJECT
  QML_NAMED_ELEMENT(WaveProjectStore)
  Q_PROPERTY(QVariantList projects READ projects NOTIFY changed)
  Q_PROPERTY(bool busy READ busy NOTIFY changed)
  Q_PROPERTY(QString error READ error NOTIFY changed)
public:
  explicit WaveProjectStore(QObject* parent = nullptr);
  QVariantList projects() const { return projects_; }
  bool busy() const { return busy_; }
  QString error() const { return error_; }
  Q_INVOKABLE void createProject(const QString& name);
  Q_INVOKABLE void recordOpened(const QString& projectId);
signals:
  void changed();
  void created(const QString& projectId, const QString& name);
private:
  QVariantList projects_;
  bool busy_ = true;
  QString error_;
};

class WaveWorkspaceHost : public QQuickItem {
  Q_OBJECT
  QML_NAMED_ELEMENT(WaveWorkspaceHost)
  Q_PROPERTY(QString statusText READ statusText NOTIFY statusChanged)
  Q_PROPERTY(QString componentDirectory READ componentDirectory NOTIFY statusChanged)
  Q_PROPERTY(QString projectId MEMBER projectId_ NOTIFY projectIdChanged)
public:
  explicit WaveWorkspaceHost(QQuickItem* parent = nullptr);
  ~WaveWorkspaceHost() override;
  QString statusText() const { return status_; }
  QString componentDirectory() const { return directory_; }
  Q_INVOKABLE bool confirmLeave();
  Q_INVOKABLE void requestBack() { emit backRequested(); }
signals:
  void statusChanged();
  void projectIdChanged();
  void projectOpened();
  void backRequested();
protected:
  void componentComplete() override;
  void geometryChange(const QRectF& next, const QRectF& old) override;
private:
  void attach(std::shared_ptr<WaveRelease> release);
  std::shared_ptr<WaveRelease> release_;
  QPointer<QQuickItem> pane_;
  QString status_;
  QString directory_;
  QString projectId_;
};
}
