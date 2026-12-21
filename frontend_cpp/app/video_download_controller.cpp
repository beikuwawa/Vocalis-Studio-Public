#include "app/video_download_controller.h"

#include <QDir>
#include <QFileInfo>
#include <QPointer>
#include <QUrl>

#include "app/clip_tool_controller.h"
#include "app/i18n_catalog.h"
#include "app/service_client.h"

namespace vocalis::app {
namespace {

QString text_of(const QVariantMap& map, const char* key) {
  return map.value(QLatin1String(key)).toString();
}

}  // namespace

VideoDownloadController::VideoDownloadController(ServiceClient* client, I18nCatalog* i18n,
                                                 ClipToolController* clip, QObject* parent)
    : QObject(parent), client_(client), i18n_(i18n), clip_(clip) {
  if (client_) {
    connect(client_, &ServiceClient::toolsEvent, this,
            [this](const QString& op, const QVariantMap& payload) {
              if (op == QLatin1String("tools.video_download.state")) applyEvent(payload);
            });
  }
  if (i18n_) {
    connect(i18n_, &I18nCatalog::languageChanged, this, [this] { emit stateChanged(); });
  }
}

bool VideoDownloadController::configured() const {
  const QString path = python_path_.trimmed();
  return !path.isEmpty() && QFileInfo(path).isFile();
}

QString VideoDownloadController::stageText() const {
  if (!i18n_) return stage_;
  QString key = QStringLiteral("video.download.stage.downloading");
  if (stage_ == QLatin1String("idle")) {
    key = QStringLiteral("video.download.stage.idle");
  } else if (stage_ == QLatin1String("starting")) {
    key = QStringLiteral("video.download.stage.starting");
  } else if (stage_ == QLatin1String("video")) {
    key = QStringLiteral("video.download.stage.video");
  } else if (stage_ == QLatin1String("audio")) {
    key = QStringLiteral("video.download.stage.audio");
  } else if (stage_ == QLatin1String("merging")) {
    key = QStringLiteral("video.download.stage.merging");
  } else if (stage_ == QLatin1String("done")) {
    key = QStringLiteral("video.download.stage.done");
  } else if (stage_ == QLatin1String("failed")) {
    key = QStringLiteral("video.download.stage.failed");
  } else if (stage_ == QLatin1String("cancelled")) {
    key = QStringLiteral("video.download.stage.cancelled");
  }
  return i18n_->text(key);
}

QString VideoDownloadController::statusText() const {
  if (!error_code_.isEmpty()) {
    return i18n_ ? i18n_->message(error_code_, error_params_) : error_code_;
  }
  if (stage_ == QLatin1String("done") && completed_) {
    return i18n_ ? i18n_->text(QStringLiteral("video.download.status.done"),
                               {{QStringLiteral("name"), result_name_}})
                 : result_name_;
  }
  if (busy_ || stage_ == QLatin1String("cancelled") || stage_ == QLatin1String("failed")) {
    return stageText();
  }
  return i18n_ ? i18n_->text(QStringLiteral("video.download.idle_status")) : QString();
}

QString VideoDownloadController::sizeLabel(qint64 bytes) const {
  const double value = static_cast<double>(bytes);
  if (value >= 1024.0 * 1024.0 * 1024.0) {
    return QStringLiteral("%1 GB").arg(value / (1024.0 * 1024.0 * 1024.0), 0, 'f', 2);
  }
  if (value >= 1024.0 * 1024.0) {
    return QStringLiteral("%1 MB").arg(value / (1024.0 * 1024.0), 0, 'f', 1);
  }
  if (value >= 1024.0) {
    return QStringLiteral("%1 KB").arg(value / 1024.0, 0, 'f', 1);
  }
  return QStringLiteral("%1 B").arg(static_cast<int>(bytes));
}

QString VideoDownloadController::statsText() const {
  if (total_bytes_ <= 0 && downloaded_bytes_ <= 0) return QString();
  const QString done = sizeLabel(downloaded_bytes_);
  QString text = total_bytes_ > 0 ? done + QStringLiteral(" / ") + sizeLabel(total_bytes_) : done;
  if (speed_ > 0.0) {
    text += QStringLiteral(" · ") + sizeLabel(static_cast<qint64>(speed_)) + QStringLiteral("/s");
  }
  return text;
}

QString VideoDownloadController::probeText() const {
  if (!probe_attempted_) return QString();
  if (probe_ok_) {
    QString text = i18n_ ? i18n_->text(QStringLiteral("video.download.probe.ok"),
                                       {{QStringLiteral("version"), probe_version_}})
                         : probe_version_;
    if (!text.isEmpty()) text += QStringLiteral(" · ");
    text += i18n_ ? i18n_->text(probe_has_curl_ ? QStringLiteral("video.download.curl_yes")
                                                : QStringLiteral("video.download.curl_no"))
                  : QString();
    return text;
  }
  const QString code = probe_code_.isEmpty() ? QStringLiteral("video_download_probe_failed")
                                             : probe_code_;
  return i18n_ ? i18n_->message(code, {{QStringLiteral("detail"), probe_detail_}})
               : code;
}

void VideoDownloadController::request(const QString& op, const QVariantMap& payload, Reply done) {
  if (!client_) return;
  QPointer<VideoDownloadController> self(this);
  client_->toolsRequest(op, payload,
                        [self, done = std::move(done)](bool ok, const QVariantMap& result,
                                                       const QString& code,
                                                       const QVariantMap& params) {
                          if (!self) return;
                          if (done) done(ok, result, code, params);
                        });
}

void VideoDownloadController::open() {
  emit openRequested();
}

void VideoDownloadController::refresh() {
  request(QStringLiteral("tools.video_download.settings.get"), {},
          [this](bool ok, const QVariantMap& result, const QString& code,
                 const QVariantMap& params) {
            if (!ok) {
              setError(code, params);
              return;
            }
            applySettings(result);
          });
  request(QStringLiteral("tools.video_download.state"), {},
          [this](bool ok, const QVariantMap& result, const QString&, const QVariantMap&) {
            if (ok && !result.isEmpty()) applyEvent(result);
          });
}

void VideoDownloadController::applySettings(const QVariantMap& payload) {
  const QString python = text_of(payload, "python").trimmed();
  const QString previous = python_path_;
  python_path_ = python;
  directory_ = text_of(payload, "effective_directory");
  if (directory_.isEmpty()) directory_ = text_of(payload, "directory");
  library_root_ = text_of(payload, "library_root");
  if (previous != python_path_) {
    probe_attempted_ = false;
    probe_ok_ = false;
    probe_has_curl_ = false;
    probe_code_.clear();
    probe_detail_.clear();
    probe_version_.clear();
  }
  emit stateChanged();
}

void VideoDownloadController::setError(const QString& code, const QVariantMap& params) {
  busy_ = false;
  completed_ = false;
  stage_ = QStringLiteral("failed");
  error_code_ = code;
  error_params_ = params;
  emit stateChanged();
}

void VideoDownloadController::start(const QString& url, const QString& quality, bool merge,
                                    const QString& cookieFile) {
  error_code_.clear();
  error_params_.clear();
  completed_ = false;
  result_path_.clear();
  result_name_.clear();
  result_directory_.clear();
  log_lines_.clear();
  downloaded_bytes_ = 0;
  total_bytes_ = 0;
  speed_ = 0.0;
  ratio_ = 0.0;
  stage_ = QStringLiteral("starting");
  busy_ = true;
  emit stateChanged();
  const QVariantMap payload{
      {QStringLiteral("url"), url.trimmed()},
      {QStringLiteral("quality"), quality},
      {QStringLiteral("merge"), merge},
      {QStringLiteral("cookie_file"), cookieFile.trimmed()},
  };
  request(QStringLiteral("tools.video_download.start"), payload,
          [this](bool ok, const QVariantMap&, const QString& code,
                 const QVariantMap& params) {
            if (!ok) setError(code, params);
          });
}

void VideoDownloadController::cancel() {
  request(QStringLiteral("tools.video_download.cancel"), {},
          [](bool, const QVariantMap&, const QString&, const QVariantMap&) {});
}

void VideoDownloadController::setPython(const QString& path) {
  const QString value = path.trimmed();
  if (python_path_ == value) return;
  python_path_ = value;
  probe_attempted_ = false;
  probe_ok_ = false;
  probe_has_curl_ = false;
  probe_code_.clear();
  probe_detail_.clear();
  probe_version_.clear();
  emit stateChanged();
  request(QStringLiteral("tools.video_download.settings.set"),
          {{QStringLiteral("python"), value}},
          [this](bool ok, const QVariantMap& result, const QString& code,
                 const QVariantMap& params) {
            if (!ok) {
              setError(code, params);
              return;
            }
            applySettings(result);
          });
}

void VideoDownloadController::setDirectory(const QString& path) {
  const QString value = path.trimmed();
  request(QStringLiteral("tools.video_download.settings.set"),
          {{QStringLiteral("directory"), value}},
          [this](bool ok, const QVariantMap& result, const QString& code,
                 const QVariantMap& params) {
            if (!ok) {
              setError(code, params);
              return;
            }
            applySettings(result);
          });
}

void VideoDownloadController::probe() {
  const QString target = python_path_.trimmed();
  if (target.isEmpty()) {
    probe_attempted_ = true;
    probe_ok_ = false;
    probe_has_curl_ = false;
    probe_code_ = QStringLiteral("video_download_python_missing");
    probe_detail_.clear();
    probe_version_.clear();
    emit stateChanged();
    return;
  }
  request(QStringLiteral("tools.video_download.probe"),
          {{QStringLiteral("python"), target}},
          [this](bool ok, const QVariantMap& result, const QString& code,
                 const QVariantMap& params) {
            if (!ok) {
              setError(code, params);
              return;
            }
            probe_attempted_ = true;
            probe_ok_ = result.value(QStringLiteral("ok")).toBool();
            probe_version_ = text_of(result, "version");
            probe_has_curl_ = result.value(QStringLiteral("curl_cffi")).toBool();
            probe_code_ = text_of(result, "code");
            probe_detail_ = text_of(result, "detail");
            emit stateChanged();
          });
}

void VideoDownloadController::applyEvent(const QVariantMap& payload) {
  const QString phase = text_of(payload, "phase");
  if (phase == QLatin1String("starting")) {
    busy_ = true;
    completed_ = false;
    stage_ = QStringLiteral("starting");
    ratio_ = 0.0;
    error_code_.clear();
    error_params_.clear();
    emit stateChanged();
    return;
  }
  if (phase == QLatin1String("running")) {
    busy_ = true;
    if (payload.contains(QStringLiteral("ratio"))) {
      ratio_ = qBound(0.0, payload.value(QStringLiteral("ratio")).toDouble(), 1.0);
    }
    if (payload.contains(QStringLiteral("log"))) {
      log_lines_.append(text_of(payload, "log"));
      while (log_lines_.size() > 200) log_lines_.removeFirst();
    } else {
      const QString stage = text_of(payload, "stage");
      if (!stage.isEmpty()) stage_ = stage;
      if (payload.contains(QStringLiteral("downloaded_bytes"))) {
        downloaded_bytes_ = payload.value(QStringLiteral("downloaded_bytes")).toLongLong();
      }
      if (payload.contains(QStringLiteral("total_bytes"))) {
        total_bytes_ = payload.value(QStringLiteral("total_bytes")).toLongLong();
      }
      if (payload.contains(QStringLiteral("speed"))) {
        speed_ = payload.value(QStringLiteral("speed")).toDouble();
      }
    }
    emit stateChanged();
    return;
  }
  if (phase == QLatin1String("done")) {
    busy_ = false;
    stage_ = QStringLiteral("done");
    ratio_ = 1.0;
    completed_ = true;
    error_code_.clear();
    error_params_.clear();
    const QVariantMap result = payload.value(QStringLiteral("result")).toMap();
    result_path_ = text_of(result, "file");
    result_name_ = text_of(result, "filename");
    result_directory_ = text_of(result, "directory");
    if (result_directory_.isEmpty() && !result_path_.isEmpty()) {
      result_directory_ = QFileInfo(result_path_).absolutePath();
    }
    emit stateChanged();
    return;
  }
  if (phase == QLatin1String("failed")) {
    busy_ = false;
    completed_ = false;
    stage_ = QStringLiteral("failed");
    error_code_ = text_of(payload, "error_code");
    error_params_ = payload.value(QStringLiteral("params")).toMap();
    if (error_params_.isEmpty() && payload.contains(QStringLiteral("detail"))) {
      error_params_.insert(QStringLiteral("detail"), text_of(payload, "detail"));
    }
    emit stateChanged();
    return;
  }
  if (phase == QLatin1String("cancelled")) {
    busy_ = false;
    completed_ = false;
    stage_ = QStringLiteral("cancelled");
    error_code_.clear();
    error_params_.clear();
    emit stateChanged();
  }
}

void VideoDownloadController::useInClip() {
  if (result_path_.isEmpty() || !clip_) return;
  const QString root = QDir::cleanPath(clip_->libraryRoot());
  const QString target = QDir::cleanPath(QFileInfo(result_path_).absoluteFilePath());
  const bool inside = !root.isEmpty()
                      && target.startsWith(root + QLatin1Char('/'), Qt::CaseInsensitive);
  if (inside) {
    clip_->reloadLibrary();
  } else {
    clip_->importVideo(QUrl::fromLocalFile(result_path_));
  }
}

}  // namespace vocalis::app
