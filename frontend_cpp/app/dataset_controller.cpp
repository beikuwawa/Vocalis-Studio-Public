#include "app/dataset_controller.h"

#include <QFileInfo>

#include "app/annotate_controller.h"
#include "app/flow_text.h"
#include "app/i18n_catalog.h"

namespace vocalis::app {
namespace {

QString text_of(const QVariantMap& map, const char* key) {
  return map.value(QLatin1String(key)).toString();
}

const char* kStepKeys[3] = {"1a", "1b", "1c"};

bool is_active_status(const QString& status) {
  return status == QLatin1String("queued") || status == QLatin1String("preflighting")
         || status == QLatin1String("running") || status == QLatin1String("cancelling");
}

}  // namespace

DatasetArtifactModel::DatasetArtifactModel(QObject* parent) : QAbstractListModel(parent) {}

int DatasetArtifactModel::rowCount(const QModelIndex& parent) const {
  return parent.isValid() ? 0 : items_.size();
}

QVariant DatasetArtifactModel::data(const QModelIndex& index, int role) const {
  if (!index.isValid() || index.row() < 0 || index.row() >= items_.size()) return {};
  const Item& item = items_.at(index.row());
  switch (role) {
    case NameRole: return item.name;
    case CountRole: return item.count;
    case SizeRole: return item.size;
    default: return {};
  }
}

QHash<int, QByteArray> DatasetArtifactModel::roleNames() const {
  return {{NameRole, "nameLabel"}, {CountRole, "countLabel"}, {SizeRole, "sizeLabel"}};
}

void DatasetArtifactModel::setItems(QVector<Item> items) {
  beginResetModel();
  items_ = std::move(items);
  endResetModel();
  emit countChanged();
}

DatasetController::DatasetController(ServiceClient* client, I18nCatalog* i18n, QObject* parent)
    : QObject(parent), client_(client), i18n_(i18n) {
  if (client_) {
    connect(client_, &ServiceClient::projectOpened, this, [this] {
      bindCanvasSpeaker({});
      if (active_) reload();
    });
    connect(client_, &ServiceClient::trainingEvent, this, &DatasetController::applyEvent);
  }
  if (i18n_) {
    connect(i18n_, &I18nCatalog::languageChanged, this, [this] {
      refreshStage();
      emit snapshotChanged();
      emit taskChanged();
      emit stateChanged();
    });
  }
}

void DatasetController::setActive(bool active) {
  if (active_ == active) return;
  active_ = active;
  if (active_ && applied_path_.isEmpty()) reload();
}

void DatasetController::bindCanvasSpeaker(const QString& speaker) {
  ++context_generation_;
  has_session_ = !speaker.isEmpty();
  session_path_ = has_session_ ? client_->openedPath() : QString();
  session_pending_ = busy_ = false;
  error_code_.clear(); error_text_.clear();
  applySnapshot({});
  applied_path_.clear();
  loaded_ = false;
}

void DatasetController::request(const QString& op, const QVariantMap& payload,
                                std::function<void(bool, const QVariantMap&, const QString&,
                                                   const QVariantMap&)> cb) {
  if (!client_) {
    if (cb) cb(false, QVariantMap(), QStringLiteral("service_not_ready"), QVariantMap());
    return;
  }
  const auto generation = context_generation_;
  client_->flowRequest(op, payload, [this, generation, cb = std::move(cb)](
      bool ok, const QVariantMap& result, const QString& code, const QVariantMap& params) {
    if (generation == context_generation_ && cb) cb(ok, result, code, params);
  });
}

void DatasetController::ensureSessionThen(std::function<void()> load) {
  const QString path = client_ ? client_->openedPath() : QString();
  if (path.isEmpty()) {
    has_session_ = false;
    emit stateChanged();
    return;
  }
  if (has_session_ && session_path_ == path) {
    load();
    return;
  }
  if (session_pending_) return;
  session_pending_ = true;
  session_path_ = path;
  request(QStringLiteral("train.session.set_project"), {{QStringLiteral("path"), path}},
          [this, load](bool ok, const QVariantMap& payload, const QString& code,
                       const QVariantMap& params) {
            session_pending_ = false;
            if (!ok) {
              setError(code, params.value(I18nCatalog::errorParameter(code)).toString());
              has_session_ = false;
              emit stateChanged();
              return;
            }
            has_session_ = true;
            load();
          });
}

void DatasetController::reload() { ensureSessionThen([this] { load(); }); }

void DatasetController::load() {
  request(QStringLiteral("flow.dataset.inspect"), {},
          [this](bool ok, const QVariantMap& payload, const QString& code,
                 const QVariantMap& params) {
            if (!ok) {
              setError(code, params.value(QStringLiteral("detail")).toString());
              return;
            }
            error_code_.clear();
            error_text_.clear();
            applySnapshot(payload);
          });
}

void DatasetController::applySnapshot(const QVariantMap& payload) {
  loaded_ = true;
  applied_path_ = client_ ? client_->openedPath() : QString();
  version_ = text_of(payload, "version");
  if (version_.isEmpty()) version_ = QStringLiteral("—");
  dataset_id_ = text_of(payload, "dataset_id");
  const QString dataset_path = text_of(payload, "dataset_path");
  annotation_ready_ = payload.value(QStringLiteral("annotation_ready")).toBool();
  dataset_path_ = dataset_path;
  dataset_path_label_ = dataset_path.isEmpty() ? QStringLiteral("—")
                                               : QFileInfo(dataset_path).fileName();
  dataset_id_ = dataset_id_.isEmpty() ? QStringLiteral("—") : dataset_id_;
  const QVariantMap project = payload.value(QStringLiteral("project")).toMap();
  speaker_id_ = text_of(project, "speaker_id");
  project_label_ = flow_identity(client_ ? client_->openedName()
                                         : project.value(QStringLiteral("name")).toString(),
                                 project.value(QStringLiteral("speaker_name")).toString());

  const QVariantMap stages = payload.value(QStringLiteral("stages")).toMap();
  int validated_steps = 0;
  int max_count = 0;
  for (int i = 0; i < 3; ++i) {
    const QVariantMap stage = stages.value(QLatin1String(kStepKeys[i])).toMap();
    step_counts_[i] = stage.value(QStringLiteral("count")).toInt();
    step_valid_[i] = stage.value(QStringLiteral("validated")).toBool();
    if (step_valid_[i]) ++validated_steps;
    max_count = qMax(max_count, step_counts_[i]);
  }

  QVector<DatasetArtifactModel::Item> items;
  const QVariantList artifacts = payload.value(QStringLiteral("artifacts")).toList();
  items.reserve(artifacts.size());
  for (const QVariant& raw : artifacts) {
    const QVariantMap row = raw.toMap();
    DatasetArtifactModel::Item item;
    item.name = text_of(row, "name");
    item.count = QString::number(row.value(QStringLiteral("count")).toInt());
    item.size = flow_bytes(row.value(QStringLiteral("size_bytes")).toLongLong());
    items.push_back(item);
  }
  artifacts_.setItems(items);

  log_lines_ = payload.value(QStringLiteral("log")).toMap()
                   .value(QStringLiteral("lines"))
                   .toStringList();
  ready_ = payload.value(QStringLiteral("ready")).toBool();
  annotation_ready_ = payload.value(QStringLiteral("annotation_ready")).toBool();

  if (i18n_) {
    main_value_ = i18n_->text(QStringLiteral("flow.dataset.count"),
                              {{QStringLiteral("count"), max_count}});
    meta_label_ = i18n_->text(QStringLiteral("flow.dataset.meta"),
                              {{QStringLiteral("validated"), validated_steps},
                               {QStringLiteral("version"), version_}});
  } else {
    main_value_ = QStringLiteral("%1").arg(max_count);
    meta_label_ = version_;
  }

  applyTask(payload.value(QStringLiteral("task")).toMap());
  refreshStage();
  emit snapshotChanged();
  emit taskChanged();
  emit stateChanged();
}

void DatasetController::applyTask(const QVariantMap& task) {
  task_id_ = text_of(task, "task_id");
  const QString status = text_of(task, "status");
  task_active_ = is_active_status(status);
  task_progress_ = task.value(QStringLiteral("progress")).toDouble();
  task_status_ = i18n_ ? i18n_->text(AnnotateController::statusKeyFor(status)) : status;
  if (!task_active_) busy_ = false;
}

QString DatasetController::step_count(int index) const {
  return index >= 0 && index < 3 ? QString::number(step_counts_[index]) : QStringLiteral("0");
}

bool DatasetController::step_validated(int index) const {
  return index >= 0 && index < 3 && step_valid_[index];
}

int DatasetController::taskSegments() const { return flow_segments(task_progress_); }

bool DatasetController::canFormat() const {
  return client_ && client_->state() == QLatin1String("ready") && has_session_ && !task_active_
         && !busy_ && annotation_ready_;
}

int DatasetController::stageState() const {
  if (task_active_) return 1;
  if (ready_) return 0;
  return 2;
}

void DatasetController::refreshStage() {
  if (!loaded_) {
    stage_value_ = i18n_ ? i18n_->text(QStringLiteral("flow.stage.not_loaded"))
                         : QStringLiteral("-");
    stage_meta_ = QString();
    return;
  }
  if (dataset_id_.isEmpty()) {
    stage_value_ = i18n_ ? i18n_->text(QStringLiteral("flow.stage.none")) : QStringLiteral("—");
    stage_meta_ = i18n_ ? i18n_->text(QStringLiteral("flow.dataset.stage_hint")) : QString();
    return;
  }
  int validated = 0;
  for (int i = 0; i < 3; ++i) {
    if (step_valid_[i]) ++validated;
  }
  stage_value_ = i18n_ ? i18n_->text(QStringLiteral("flow.stage.steps"),
                                     {{QStringLiteral("done"), validated}})
                       : QString::number(validated);
  stage_meta_ = meta_label_;
}

void DatasetController::runFormat() {
  if (!canFormat()) return;
  busy_ = true;
  task_active_ = true;
  task_progress_ = 0.0;
  task_status_ = i18n_ ? i18n_->text(QStringLiteral("flow.task.submitting"))
                       : QStringLiteral("submitting");
  emit taskChanged();
  request(QStringLiteral("task.submit"), {{QStringLiteral("kind"), QStringLiteral("dataset_all")},
                                         {QStringLiteral("project_path"), session_path_},
                                         {QStringLiteral("speaker_id"), speaker_id_},
                                         {QStringLiteral("gsv_version"), version_}},
          [this](bool ok, const QVariantMap& payload, const QString& code,
                 const QVariantMap& params) {
            if (!ok) {
              busy_ = false;
              task_active_ = false;
              setError(code, params.value(QStringLiteral("detail")).toString());
              emit taskChanged();
              emit stateChanged();
              return;
            }
            task_id_ = text_of(payload, "task_id");
          });
}

void DatasetController::applyEvent(const QString& op, const QVariantMap& payload) {
  if (payload.contains(QStringLiteral("speaker_id")) &&
      (text_of(payload, "speaker_id") != speaker_id_ || text_of(payload, "project_id") != client_->openedProjectId())) return;
  if (op == QLatin1String("train.annotation.changed") && has_session_
      && text_of(payload, "application") == QLatin1String("applied")) {
    load();
    return;
  }
  if (op != QLatin1String("task.changed")) return;
  const QString task_id = text_of(payload, "task_id");
  if (!task_id.isEmpty() && (task_id == task_id_ || busy_)) {
    busy_ = false;
    reload();
  }
}

void DatasetController::setError(const QString& code, const QString& detail) {
  error_code_ = code;
  error_text_ = detail;
  emit stateChanged();
}

QString DatasetController::errorLabel() const {
  if (error_code_.isEmpty()) return QString();
  return i18n_ ? i18n_->message(error_code_, {{I18nCatalog::errorParameter(error_code_), error_text_}})
               : error_code_;
}

QString DatasetController::label(const QString& key) const {
  return i18n_ ? i18n_->text(key) : key;
}

}  // namespace vocalis::app
