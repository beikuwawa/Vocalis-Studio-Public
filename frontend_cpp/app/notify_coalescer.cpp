#include "app/notify_coalescer.h"

namespace vocalis::app {

NotifyCoalescer::NotifyCoalescer(QObject* parent) : QObject(parent) {
  timer_.setSingleShot(true);
  connect(&timer_, &QTimer::timeout, this, &NotifyCoalescer::flush);
}

void NotifyCoalescer::request(int flags) {
  flags_ |= flags;
  if (!timer_.isActive()) timer_.start(0);
}

void NotifyCoalescer::flush() {
  const int flags = flags_;
  flags_ = 0;
  if (flags) emit fire(flags);
}

}  // namespace vocalis::app
