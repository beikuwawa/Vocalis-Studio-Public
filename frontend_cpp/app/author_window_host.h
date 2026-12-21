#pragma once

#include <QImage>
#include <QObject>
#include <QMutex>
#include <QPointer>
#include <QQuickImageProvider>
#include <QQuickItem>
#include <QQuickWindow>
#include <memory>

namespace vocalis::app {

// UI-only, one static snapshot of this application's own parent window.
// No project state, files, external windows, or author business operations.
struct AuthorBackdropImage {
  QMutex mutex;
  QImage image;
};

class AuthorBackdropProvider final : public QQuickImageProvider {
 public:
  explicit AuthorBackdropProvider(std::shared_ptr<AuthorBackdropImage> image);
  QImage requestImage(const QString&, QSize*, const QSize&) override;
 private:
  std::shared_ptr<AuthorBackdropImage> image_;
};

class AuthorWindowHost final : public QObject {
  Q_OBJECT
  Q_PROPERTY(bool active READ active NOTIFY changed)
  Q_PROPERTY(QString backdropSource READ backdropSource NOTIFY changed)
 public:
  explicit AuthorWindowHost(QObject* parent = nullptr);
  bool active() const { return active_; }
  QString backdropSource() const { return backdrop_source_; }
  QQuickImageProvider* createImageProvider() const;
  Q_INVOKABLE void present(QQuickWindow* parentWindow);
  Q_INVOKABLE void release();
 signals:
  void changed();
 private:
  std::shared_ptr<AuthorBackdropImage> image_;
  bool active_ = false;
  quint64 generation_ = 0;
  QString backdrop_source_;
  QPointer<QQuickItem> previous_focus_;
};
}  // namespace vocalis::app
