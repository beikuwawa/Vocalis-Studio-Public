#include "app/audio_desk_controller.h"

#include <QDrag>
#include <QMimeData>
#include <QQuickWindow>
#include <QUuid>

namespace vocalis::app {
AudioDeskController::AudioDeskController(ServiceClient* client, QObject* parent)
    : QObject(parent), client_(client) {
  connect(client_, &ServiceClient::projectOpened, this, [this] {
    if (path_ == client_->openedPath() && projectId_ == client_->openedProjectId()) return;
    invalidateScope();
    path_ = client_->openedPath();
    projectId_ = client_->openedProjectId();
    emit projectChanged();
  });
  connect(client_, &ServiceClient::deskEvent, this, [this](const QString& op, const QVariantMap& data) {
    if (data.value("action").toString() == QLatin1String("install")
        || (active_ && data.value("project_id").toString() == projectId_
            && (!data.contains("project_path") || data.value("project_path").toString() == path_)))
      emit event(op, data);
  });
}
void AudioDeskController::invalidateScope() {
  ++generation_;
  dragToken_.clear();
  dragBinding_.clear();
  if (used_) {
    client_->landRequest(QStringLiteral("desk.media.deactivate"),
                         {{"project_path", path_}, {"project_id", projectId_}}, {});
    used_ = false;
  }
}

void AudioDeskController::setProductionActive(bool active) {
  if (active_ == active) return;
  if (!active) emit leavingProduction();  // Flush the current draft before invalidating writes.
  active_ = active;
  if (!active_) {
    invalidateScope();
    emit projectChanged();
  }
}

void AudioDeskController::open() {
  if (active_ && !client_->openedPath().isEmpty()) {
    used_ = true;
    emit openRequested();
  }
}
QString AudioDeskController::request(const QString& op, QVariantMap payload) {
  const bool media = op.startsWith("desk.media.");
  // Component settings also work on the home screen, without an open production project.
  const bool component = op == QLatin1String("audio_desk.speech.component")
      || op == QLatin1String("audio_desk.speech.configure")
      || op == QLatin1String("audio_desk.speech.install")
      || (op == QLatin1String("audio_desk.speech.cancel")
          && payload.value("action").toString() == QLatin1String("install")
          && payload.value("material_id").toString().isEmpty());
  if (!component) {
    if (!active_ || (!media && !op.startsWith("audio_desk.speech."))) return {};
    payload.insert("project_path", client_->openedPath());
    payload.insert("project_id", client_->openedProjectId());
  }
  Request req{op, QUuid::createUuid().toString(QUuid::WithoutBraces), payload, generation_};
  // Post once so the caller can register its result handler even on immediate transport failure.
  if (media) {
    waiting_.enqueue(req);
    QMetaObject::invokeMethod(this, &AudioDeskController::sendNext, Qt::QueuedConnection);
  } else {
    QMetaObject::invokeMethod(this, [this, req, component] {
      if (component || req.generation == generation_) send(req, false);
    }, Qt::QueuedConnection);
  }
  return req.id;
}
void AudioDeskController::sendNext() {
  if (sendingMedia_) return;
  // Drafts already accepted on the previous visit can finish for that project.
  while (!waiting_.isEmpty()) {
    const auto& next = waiting_.head();
    if (next.generation == generation_ || (next.op == QLatin1String("desk.media.draft")
        && next.payload.value("project_path").toString() == path_
        && next.payload.value("project_id").toString() == projectId_)) break;
    waiting_.dequeue();
  }
  if (waiting_.isEmpty()) return;
  sendingMedia_ = true;
  send(waiting_.dequeue(), true);
}
void AudioDeskController::send(const Request& req, bool queued) {
  client_->landRequest(req.op, req.payload,
      [this, req, queued](bool ok, const QVariantMap& result, const QString& code, const QVariantMap& params) {
    if (!req.payload.contains("project_id") ||
        (req.generation == generation_ && req.payload.value("project_path").toString() == client_->openedPath()
         && req.payload.value("project_id").toString() == client_->openedProjectId())) {
      const QString detail = params.value("detail").toString();
      const QString error = !detail.isEmpty() ? detail : !code.isEmpty() ? code : tr("音频调度台请求失败");
      emit replied(req.op, req.id, result, ok ? QString() : error);
    }
    if (queued) {
      sendingMedia_ = false;
      sendNext();
    }
  });
}
bool AudioDeskController::beginDrag(QQuickItem* item, const QString& kind, QVariantMap binding) {
  if (!active_ || !item || !item->window() || client_->openedPath().isEmpty() || !dragToken_.isEmpty()) return false;
  if (kind != "track" && kind != "material") return false;
  if ((kind == "track" && (binding.value("item_id").toString().isEmpty()
      || (binding.value("base_id").toString().isEmpty() && binding.value("directory_revision").toString().isEmpty())))
      || (kind == "material" && binding.value("material_id").toString().isEmpty())) return false;
  dragKind_ = kind;
  dragToken_ = QUuid::createUuid().toString(QUuid::WithoutBraces);
  binding.insert("project_id", client_->openedProjectId());
  binding.insert("project_path", client_->openedPath());
  dragBinding_ = binding;
  auto* mime = new QMimeData;
  mime->setData(QStringLiteral("application/x-vocalis-desk-").append(kind), dragToken_.toUtf8());
  auto* drag = new QDrag(item->window());
  drag->setMimeData(mime);
  const auto action = drag->exec(Qt::CopyAction, Qt::CopyAction);
  drag->deleteLater();
  dragToken_.clear();
  dragBinding_.clear();
  return action == Qt::CopyAction;
}
QVariantMap AudioDeskController::takeDrop(const QString& token, const QString& kind) {
  if (!active_ || token.isEmpty() || token != dragToken_ || kind != dragKind_
      || dragBinding_.value("project_id").toString() != client_->openedProjectId()
      || dragBinding_.value("project_path").toString() != client_->openedPath()) return {};
  dragToken_.clear();
  return dragBinding_;
}
bool AudioDeskController::submitDrop(const QString& token, const QVariantMap& target) {
  const auto material = takeDrop(token, "material");
  if (material.isEmpty() || target.value("item_id").toString().isEmpty()) return false;
  emit assignRequested(material, target);
  return true;
}
}  // namespace vocalis::app
