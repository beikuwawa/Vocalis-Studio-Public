#pragma once

#include <QObject>
#include <QUrl>

namespace vocalis::app {

// Stateless release notification. No installer, user preferences or project data.
class UpdateNotice final : public QObject {
  Q_OBJECT
  Q_PROPERTY(bool configured READ configured CONSTANT)
  Q_PROPERTY(bool checking READ checking NOTIFY changed)
  Q_PROPERTY(bool available READ available NOTIFY changed)
  Q_PROPERTY(QString status READ status NOTIFY changed)
  Q_PROPERTY(QString build READ build CONSTANT)

 public:
  explicit UpdateNotice(QObject* parent);
  bool configured() const { return !manifest_.isEmpty(); }
  bool checking() const { return checking_; }
  bool available() const { return !notes_.isEmpty(); }
  QString status() const { return status_; }
  QString build() const { return current_ > 0 ? QString::number(current_) : QString(); }
  Q_INVOKABLE void check();
  Q_INVOKABLE void openNotes();

 signals:
  void changed();

 private:
  void accept(const QByteArray& body);
  QUrl manifest_;
  QUrl notes_;
  qint64 current_ = 0;
  QString status_;
  bool checking_ = false;
};

}  // namespace vocalis::app
