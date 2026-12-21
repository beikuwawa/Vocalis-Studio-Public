#include "app/waveform_item.h"

#include <QFile>
#include <QCache>
#include <QCoreApplication>
#include <QFutureWatcher>
#include <QPointer>
#include <QPromise>
#include <QThreadPool>
#include <QPainter>
#include <QQuickWindow>
#include <QSGImageNode>
#include <QSGRendererInterface>
#include <QSGTexture>
#include <QtMath>
#include <QSGFlatColorMaterial>
#include <QSGGeometryNode>
#include <QtGlobal>
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>

namespace vocalis::app {
namespace {

constexpr int kMaxColumns = 4096;   // 与协议侧 bins 上限一致（audio_edits.waveform_peaks 8k 上限的一半）
constexpr int kTickLimit = 12;      // 时间轴最多画 12 个刻度，超出按整秒倍率抽稀

void setVertex(QSGGeometry::ColoredPoint2D* v, float x, float y, const QColor& c) {
  v->set(x, y, static_cast<uchar>(c.red()), static_cast<uchar>(c.green()),
         static_cast<uchar>(c.blue()), static_cast<uchar>(c.alpha()));
}

}  // namespace

PeaksData parse_peaks_blob(const QByteArray& blob) {
  PeaksData out;
  if (blob.size() < static_cast<int>(sizeof(PeaksHeader))) {
    out.error = QStringLiteral("peaks_truncated");
    return out;
  }
  PeaksHeader header{};
  std::memcpy(&header, blob.constData(), sizeof(header));
  if (std::memcmp(header.magic, "VOCP", 4) != 0 || header.version != 1) {
    out.error = QStringLiteral("peaks_bad_magic");
    return out;
  }
  if (header.columns == 0 || header.columns > kMaxColumns) {
    out.error = QStringLiteral("peaks_bad_columns");
    return out;
  }
  const qint64 expected = static_cast<qint64>(sizeof(PeaksHeader)) +
                          static_cast<qint64>(header.columns) * 2 * sizeof(float);
  if (blob.size() != expected) {
    out.error = QStringLiteral("peaks_size_mismatch");
    return out;
  }
  out.columns = static_cast<int>(header.columns);
  out.samples.resize(out.columns * 2);
  std::memcpy(out.samples.data(), blob.constData() + sizeof(PeaksHeader),
              static_cast<size_t>(out.columns) * 2 * sizeof(float));
  return out;
}

WaveformItem::WaveformItem(QQuickItem* parent) : QQuickItem(parent) {
  setFlag(ItemHasContents, true);
  setAntialiasing(false);  // 顶点色三角自带硬边，AA 只会多一遍几何
}

void WaveformItem::setPeaksPath(const QString& path) {
  if (peaks_path_ == path) return;
  peaks_path_ = path;
  scheduleReload();
  emit dataChanged();
}

void WaveformItem::setPeaksSha256(const QString& sha) {
  if (peaks_sha_ == sha) return;
  peaks_sha_ = sha;
  scheduleReload();
  emit dataChanged();
}

void WaveformItem::scheduleReload() {
  if (!complete_ || reload_pending_) return;
  reload_pending_ = true;
  QMetaObject::invokeMethod(this, [this] {
    reload_pending_ = false;
    reload();
  }, Qt::QueuedConnection);
}

void WaveformItem::setDurationMs(qint64 ms) {
  if (duration_ms_ == ms) return;
  duration_ms_ = ms;
  markGeometryDirty();  // 刻度密度随总时长变
  emit dataChanged();
}

void WaveformItem::setWaveColor(const QColor& color) {
  if (wave_color_ == color) return;
  wave_color_ = color;
  markGeometryDirty();
  emit styleChanged();
}

void WaveformItem::setTickColor(const QColor& color) {
  if (tick_color_ == color) return;
  tick_color_ = color;
  markGeometryDirty();
  emit styleChanged();
}

void WaveformItem::setBaselineColor(const QColor& color) {
  if (baseline_color_ == color) return;
  baseline_color_ = color;
  markGeometryDirty();
  emit styleChanged();
}

void WaveformItem::componentComplete() {
  QQuickItem::componentComplete();
  complete_ = true;
  reload();  // 昂贵初始化（文件 I/O + 首次几何）只在这里做一次
}

void WaveformItem::reload() {
  if (peaks_path_.isEmpty()) applyPeaks({});
  else requestPeaks(peaks_path_, peaks_sha_, this);
}

void WaveformItem::prefetch(const QString& path, const QString& sha) {
  if (!path.isEmpty() && !sha.isEmpty()) requestPeaks(path, sha, nullptr);
}

void WaveformItem::requestPeaks(const QString& path, const QString& sha, WaveformItem* item) {
  // Both maps live on the GUI thread. Jobs read only immutable peak files; recycled
  // delegates subscribe to their current identity, never to an index in the list.
  static QCache<QString, PeaksData> ready(384);
  static QHash<QString, QList<QPointer<WaveformItem>>> waiting;
  const QString key = path + QChar::Null + sha;
  if (!sha.isEmpty()) {
    if (const PeaksData* parsed = ready.object(key)) {
      if (item) item->applyPeaks(*parsed);
      return;
    }
  }
  const bool started = waiting.contains(key);
  auto& watchers = waiting[key];
  if (item) {
    if (!watchers.contains(item)) watchers.append(item);
    if (item->hasData() || !item->dataError().isEmpty()) item->applyPeaks({});
  }
  if (started) return;
  auto* watcher = new QFutureWatcher<PeaksData>(QCoreApplication::instance());
  QObject::connect(watcher, &QFutureWatcher<PeaksData>::finished, watcher, [watcher, key, path, sha] {
    const PeaksData parsed = watcher->result();
    if (parsed.error.isEmpty() && !sha.isEmpty()) ready.insert(key, new PeaksData(parsed));
    const auto subscribers = waiting.take(key);
    for (const auto& target : subscribers) {
      if (target && target->peaks_path_ == path && target->peaks_sha_ == sha) target->applyPeaks(parsed);
    }
    watcher->deleteLater();
  });
  QPromise<PeaksData> result;
  result.start();
  watcher->setFuture(result.future());
  QThreadPool::globalInstance()->start([path, promise = std::move(result)]() mutable {
    QFile file(path);
    PeaksData parsed;
    if (file.open(QIODevice::ReadOnly)) parsed = parse_peaks_blob(file.readAll());
    else parsed.error = QStringLiteral("peaks_unreadable");
    if (qEnvironmentVariableIsSet("VOCALIS_WAVE_DEBUG"))
      qInfo().noquote() << "[wave] read peaks" << path << parsed.columns << parsed.error;
    promise.addResult(std::move(parsed));
    promise.finish();
  });
}

void WaveformItem::displayPeakEnvelope(const PeaksData& parsed) {
  applyPeaks(parsed);
}

void WaveformItem::applyPeaks(const PeaksData& parsed) {
  peaks_ = parsed.samples;
  columns_ = parsed.columns;
  data_error_ = parsed.error;
  markGeometryDirty();
  if (qEnvironmentVariableIsSet("VOCALIS_WAVE_DEBUG")) {
    std::fprintf(stderr, "[wave] path=%s sha=%s columns=%d error=%s\n",
                 peaks_path_.toUtf8().constData(), peaks_sha_.toUtf8().constData(), columns_,
                 data_error_.toUtf8().constData());
    std::fflush(stderr);
  }
  emit dataChanged();
}

void WaveformItem::geometryChange(const QRectF& newGeometry, const QRectF& oldGeometry) {
  QQuickItem::geometryChange(newGeometry, oldGeometry);
  if (newGeometry.size() != oldGeometry.size()) markGeometryDirty();
}

void WaveformItem::markGeometryDirty() {
  update();
}

QSGNode* WaveformItem::updatePaintNode(QSGNode* node, UpdatePaintNodeData*) {
  const QSizeF size = QSizeF(width(), height());
  if (size.width() <= 0 || size.height() <= 0 || columns_ == 0) {
    delete node;  // 空态：不留节点（空态文案由 QML 画，不进场景图批次数）
    rendered_columns_ = rendered_vertices_ = 0;
    return nullptr;
  }

  const float w = static_cast<float>(size.width());
  const float h = static_cast<float>(size.height());
  const float mid = h / 2.0f;
  const double seconds = duration_ms_ / 1000.0;
  const int tick_step = std::max(1, static_cast<int>(std::ceil(seconds / kTickLimit)));
  const int tick_count = seconds < 1.0 ? 0 : std::min(kTickLimit, static_cast<int>(seconds / tick_step));
  auto tick_x = [&](int t) { return w * static_cast<float>((t + 1) * tick_step) / static_cast<float>(seconds); };
  auto band = [&](int i) {
    const float x0 = w * i / columns_;
    const float x1 = std::max(w * (i + 1) / columns_, x0 + 1.0f);
    const float high = std::clamp(peaks_.at(2 * i + 1), -1.0f, 1.0f);
    const float low = std::clamp(peaks_.at(2 * i), -1.0f, 1.0f);
    return QRectF(QPointF(x0, mid - high * mid), QPointF(x1, mid - low * mid));
  };
  if (window() && window()->rendererInterface()->graphicsApi() == QSGRendererInterface::Software) {
    // The Qt software scene graph paints its own image nodes, but not our triangle material.
    delete node;
    const qreal dpr = window()->effectiveDevicePixelRatio();
    QImage image(QSize(qCeil(w * dpr), qCeil(h * dpr)), QImage::Format_ARGB32_Premultiplied);
    if (image.isNull()) return nullptr;
    image.setDevicePixelRatio(dpr);
    image.fill(Qt::transparent);
    {
      QPainter painter(&image);
      for (int i = 0; i < columns_; ++i) painter.fillRect(band(i), wave_color_);
      painter.fillRect(QRectF(0, mid, w, 1), baseline_color_);
      for (int i = 0; i < tick_count; ++i) painter.fillRect(QRectF(tick_x(i), h - 6, 1, 6), tick_color_);
    }
    auto* texture = window()->createTextureFromImage(image);
    if (!texture) return nullptr;
    auto* surface = window()->createImageNode();
    if (!surface) { delete texture; return nullptr; }
    surface->setOwnsTexture(true);
    surface->setTexture(texture);
    surface->setRect(boundingRect());
    rendered_columns_ = columns_;
    rendered_vertices_ = 0;
    return surface;
  }

  // 三个颜色组各一个子几何节点（FlatColorMaterial 一组一色）：波形包络、
  // 零电平基线、时间轴刻度。子节点按序号惰性建，脏时整组重建。
  auto* root = node ? node : new QSGNode;
  auto ensure_group = [root](int index, const QColor& color) -> QSGGeometryNode* {
    QSGGeometryNode* group = nullptr;
    if (index < root->childCount()) {
      group = static_cast<QSGGeometryNode*>(root->childAtIndex(index));
    } else {
      group = new QSGGeometryNode;
      auto* geometry = new QSGGeometry(QSGGeometry::defaultAttributes_Point2D(), 0);
      geometry->setDrawingMode(QSGGeometry::DrawTriangles);
      geometry->setVertexDataPattern(QSGGeometry::StaticPattern);
      group->setGeometry(geometry);
      group->setFlag(QSGNode::OwnsGeometry);
      auto* material = new QSGFlatColorMaterial;
      material->setColor(color);
      group->setMaterial(material);
      group->setFlag(QSGNode::OwnsMaterial);
      root->appendChildNode(group);
    }
    static_cast<QSGFlatColorMaterial*>(group->material())->setColor(color);
    group->markDirty(QSGNode::DirtyMaterial);
    return group;
  };

  // 非索引三角形：每个矩形 6 个顶点（1024 列约 6k 顶点，静态上传一次）。
  auto write_quad = [](QSGGeometry::Point2D* v, float x0, float y0, float x1, float y1) {
    v[0].set(x0, y0);
    v[1].set(x1, y0);
    v[2].set(x1, y1);
    v[3].set(x0, y0);
    v[4].set(x1, y1);
    v[5].set(x0, y1);
  };

  // ---- 波形包络 ----
  auto* wave_group = ensure_group(0, wave_color_);
  QSGGeometry* wave_geometry = wave_group->geometry();
  wave_geometry->allocate(columns_ * 6);
  auto* verts = wave_geometry->vertexDataAsPoint2D();
  if (!verts) {
    delete root;
    return nullptr;
  }
  for (int i = 0; i < columns_; ++i) {
    const auto rect = band(i);
    write_quad(&verts[i * 6], rect.left(), rect.top(), rect.right(), rect.bottom());
  }
  wave_geometry->markVertexDataDirty();
  wave_group->markDirty(QSGNode::DirtyGeometry);

  // ---- 零电平基线 ----
  auto* baseline_group = ensure_group(1, baseline_color_);
  QSGGeometry* baseline_geometry = baseline_group->geometry();
  baseline_geometry->allocate(6);
  write_quad(baseline_geometry->vertexDataAsPoint2D(), 0.0f, mid, w, mid + 1.0f);
  baseline_geometry->markVertexDataDirty();
  baseline_group->markDirty(QSGNode::DirtyGeometry);

  // ---- 时间轴刻度：底部 6 逻辑像素短竖线 ----
  auto* tick_group = ensure_group(2, tick_color_);
  QSGGeometry* tick_geometry = tick_group->geometry();
  tick_geometry->allocate(tick_count * 6);
  verts = tick_geometry->vertexDataAsPoint2D();
  if (tick_count > 0 && verts) {
    for (int t = 0; t < tick_count; ++t) {
      const float x = tick_x(t);
      write_quad(&verts[t * 6], x, h - 6.0f, x + 1.0f, h);
    }
    tick_geometry->markVertexDataDirty();
    tick_group->markDirty(QSGNode::DirtyGeometry);
  }

  rendered_columns_ = columns_;
  rendered_vertices_ = columns_ * 6 + 6 + tick_count * 6;
  if (qEnvironmentVariableIsSet("VOCALIS_WAVE_DEBUG")) {
    std::fprintf(stderr, "[wave] paint size=%fx%f verts=%d ticks=%d\n", w, h,
                 rendered_vertices_, tick_count);
    std::fflush(stderr);
  }
  return root;
}

}  // namespace vocalis::app
