#include "app/author_window_host.h"

#include <QFutureWatcher>
#include <QMutexLocker>
#include <QPointer>
#include <QPromise>
#include <QThreadPool>
#include <algorithm>

namespace vocalis::app {
namespace {
// Downsample then three small box passes. Work is CPU-only and off the GUI
// thread; resizing the parent stretches this one snapshot rather than recapturing.
QImage blurredSnapshot(const QImage& source) {
  if (source.isNull()) return {};
  QImage current = source.scaled(std::max(1, source.width() / 4),
                                std::max(1, source.height() / 4),
                                Qt::IgnoreAspectRatio, Qt::SmoothTransformation)
                       .convertToFormat(QImage::Format_RGB32);
  constexpr int radius = 4;
  for (int pass = 0; pass < 3; ++pass) {
    for (int axis = 0; axis < 2; ++axis) {
      QImage next(current.size(), QImage::Format_RGB32);
      const int length = axis == 0 ? current.width() : current.height();
      const int lines = axis == 0 ? current.height() : current.width();
      for (int line = 0; line < lines; ++line) {
        int red = 0, green = 0, blue = 0;
        auto pixel = [&](int offset) {
          offset = std::clamp(offset, 0, length - 1);
          return current.pixel(axis == 0 ? offset : line, axis == 0 ? line : offset);
        };
        for (int n = -radius; n <= radius; ++n) {
          const QRgb p = pixel(n);
          red += qRed(p); green += qGreen(p); blue += qBlue(p);
        }
        for (int offset = 0; offset < length; ++offset) {
          constexpr int count = radius * 2 + 1;
          next.setPixel(axis == 0 ? offset : line, axis == 0 ? line : offset,
                        qRgb(red / count, green / count, blue / count));
          const QRgb out = pixel(offset - radius);
          const QRgb in = pixel(offset + radius + 1);
          red += qRed(in) - qRed(out);
          green += qGreen(in) - qGreen(out);
          blue += qBlue(in) - qBlue(out);
        }
      }
      current = std::move(next);
    }
  }
  return current;
}
}  // namespace

AuthorBackdropProvider::AuthorBackdropProvider(std::shared_ptr<AuthorBackdropImage> image)
    : QQuickImageProvider(QQuickImageProvider::Image), image_(std::move(image)) {}
QImage AuthorBackdropProvider::requestImage(const QString&, QSize* size, const QSize& requested) {
  QMutexLocker lock(&image_->mutex);
  if (size) *size = image_->image.size();
  if (requested.isValid()) return image_->image.scaled(requested, Qt::IgnoreAspectRatio,
                                                       Qt::SmoothTransformation);
  return image_->image;
}

AuthorWindowHost::AuthorWindowHost(QObject* parent)
    : QObject(parent), image_(std::make_shared<AuthorBackdropImage>()) {}
QQuickImageProvider* AuthorWindowHost::createImageProvider() const {
  return new AuthorBackdropProvider(image_);
}
void AuthorWindowHost::present(QQuickWindow* parentWindow) {
  if (active_) return;  // One snapshot per open, never capture the overlay itself.
  previous_focus_ = parentWindow ? parentWindow->activeFocusItem() : nullptr;
  const QImage snapshot = parentWindow ? parentWindow->grabWindow() : QImage();
  active_ = true;
  const quint64 generation = ++generation_;
  emit changed();
  // 后台只算图，不回指本对象：结果经 QFutureWatcher(this) 回主线程，
  // 宿主析构时 watcher 作为子对象一起销毁，工作线程无从解引用已死的 this。
  auto* watcher = new QFutureWatcher<QImage>(this);
  connect(watcher, &QFutureWatcher<QImage>::finished, this, [this, watcher, generation] {
    const QImage blurred = watcher->result();
    watcher->deleteLater();
    if (!active_ || generation_ != generation) return;
    {
      QMutexLocker lock(&image_->mutex);
      image_->image = blurred;
    }
    backdrop_source_ = blurred.isNull() ? QString()
        : QStringLiteral("image://authorBackdrop/") + QString::number(generation);
    emit changed();
  });
  QPromise<QImage> result;
  result.start();
  watcher->setFuture(result.future());
  QThreadPool::globalInstance()->start([snapshot, promise = std::move(result)]() mutable {
    const QImage blurred = blurredSnapshot(snapshot);
    promise.addResult(blurred);
    promise.finish();
  });
}
void AuthorWindowHost::release() {
  ++generation_;  // A late blur result cannot leave a mask on the parent.
  active_ = false;
  backdrop_source_.clear();
  {
    QMutexLocker lock(&image_->mutex);
    image_->image = {};
  }
  emit changed();
  if (previous_focus_) previous_focus_->forceActiveFocus(Qt::OtherFocusReason);
  previous_focus_.clear();
}
}  // namespace vocalis::app
