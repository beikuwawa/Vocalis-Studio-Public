#pragma once

#include "app/service_client.h"
#include <QPointer>
#include <QQueue>
#include <QQuickItem>

namespace vocalis::app {
class AudioDeskController : public QObject {
  Q_OBJECT
 public:
  explicit AudioDeskController(ServiceClient* client, QObject* parent = nullptr);
  void setProductionActive(bool active);
  Q_INVOKABLE void open();
  Q_INVOKABLE QString request(const QString& op, QVariantMap payload = {});
  Q_INVOKABLE QString localPath(const QUrl& url) const { return url.isLocalFile() ? url.toLocalFile() : QString(); }
  Q_INVOKABLE bool beginDrag(QQuickItem* item, const QString& kind, QVariantMap binding);
  Q_INVOKABLE QVariantMap takeDrop(const QString& token, const QString& kind);
  Q_INVOKABLE bool submitDrop(const QString& token, const QVariantMap& target);
 signals:
  void openRequested();
  void leavingProduction();
  void projectChanged();
  void replied(const QString& op, const QString& requestId, const QVariantMap& result, const QString& error);
  void event(const QString& op, const QVariantMap& payload);
  void assignRequested(const QVariantMap& material, const QVariantMap& target);
 private:
  struct Request {
    QString op, id;
    QVariantMap payload;
    quint64 generation;
  };
  void send(const Request& req, bool queued);
  void invalidateScope();
  void sendNext();
  ServiceClient* client_;
  QString path_, projectId_, dragToken_, dragKind_;
  QVariantMap dragBinding_;
  QQueue<Request> waiting_;
  bool sendingMedia_ = false;
  bool active_ = false;
  bool used_ = false;
  quint64 generation_ = 0;
};
}  // namespace vocalis::app
