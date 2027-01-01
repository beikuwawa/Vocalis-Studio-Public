#include "app/training_controller.h"
#include "app/diagnostic.h"

#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QPointer>
#include <QTimer>
#include <QtGlobal>

#include <iterator>  // std::size（契约表的已知码判定）

#include "app/i18n_catalog.h"
#include "app/flow_text.h"

namespace vocalis::app {
namespace {

constexpr int kEventLines = 40;
constexpr int kDetailLogLines = 40;

QString text_of(const QVariantMap& map, const char* key) {
  return map.value(QLatin1String(key)).toString();
}

// 任务 kind/status 原始码全集（voicepack_ui/gsv_task_contract.py 的契约值）。
// 只对已知码走目录（training.task.kind/status.<code>），未知码原样透出——
// 后端新增码不该在前端退化成键名。
const char* const kTaskKinds[] = {
    "asr",         "inference",   "dataset_1a", "dataset_1b", "dataset_1c",
    "dataset_all", "sovits_train", "gpt_train",
};
const char* const kTaskStatuses[] = {
    "queued",  "preflighting", "running",   "cancelling", "succeeded",
    "partial", "paused",       "failed",    "cancelled",  "interrupted",
};

bool is_known(const char* const* table, int size, const QString& code) {
  for (int i = 0; i < size; ++i) {
    if (code == QLatin1String(table[i])) return true;
  }
  return false;
}

}  // namespace

// ---------------------------------------------------------------- 任务模型

TrainingTaskModel::TrainingTaskModel(QObject* parent) : QAbstractListModel(parent) {}

int TrainingTaskModel::rowCount(const QModelIndex& parent) const {
  return parent.isValid() ? 0 : items_.size();
}

QVariant TrainingTaskModel::data(const QModelIndex& index, int role) const {
  if (!index.isValid() || index.row() < 0 || index.row() >= items_.size()) return {};
  const Item& item = items_.at(index.row());
  switch (role) {
    case TaskIdRole: return item.task_id;
    case KindRole: return item.kind_label.isEmpty() ? item.kind : item.kind_label;
    case StatusRole: return item.status_label.isEmpty() ? item.status : item.status_label;
    case ProgressRole: return item.progress;
    case ProgressLabelRole: return item.progress_label;
    case ActiveRole: return item.active;
    case UpdatedRole: return item.updated;
    default: return {};
  }
}

QHash<int, QByteArray> TrainingTaskModel::roleNames() const {
  return {{TaskIdRole, "taskId"}, {KindRole, "kindLabel"}, {StatusRole, "statusLabel"},
          {ProgressRole, "progress"}, {ProgressLabelRole, "progressLabel"},
          {ActiveRole, "active"}, {UpdatedRole, "updated"}};
}

void TrainingTaskModel::setItems(QVector<Item> items) {
  beginResetModel();
  items_ = std::move(items);
  endResetModel();
  emit countChanged();
}

TrainingTaskModel::Item TrainingTaskModel::itemCopy(int row) const {
  return row >= 0 && row < items_.size() ? items_.at(row) : Item();
}

// ---------------------------------------------------------------- 损失模型

TrainingLossModel::TrainingLossModel(QObject* parent) : QAbstractListModel(parent) {}

int TrainingLossModel::rowCount(const QModelIndex& parent) const {
  return parent.isValid() ? 0 : ratios_.size();
}

QVariant TrainingLossModel::data(const QModelIndex& index, int role) const {
  if (!index.isValid() || index.row() < 0 || index.row() >= ratios_.size()) return {};
  if (role == RatioRole) return ratios_.at(index.row());
  return {};
}

QHash<int, QByteArray> TrainingLossModel::roleNames() const {
  return {{RatioRole, "ratio"}};
}

void TrainingLossModel::setRatios(QVector<qreal> ratios) {
  beginResetModel();
  ratios_ = std::move(ratios);
  endResetModel();
  emit countChanged();
}

void TrainingLossModel::setSeries(QVector<QPair<QString, QVector<qreal>>> series,
                                  QStringList names, const QVariantMap& sampleSteps,
                                  const QVariantMap& sampleEpochs) {
  QVariantList projected;
  QVector<qreal> flattened;
  for (const auto& entry : series) {
    QVariantMap row;
    row.insert(QStringLiteral("name"), entry.first);
    const QString title = entry.first == QLatin1String("g")
        ? (names.contains(QStringLiteral("d")) ? QStringLiteral("G") : QStringLiteral("CFM Loss"))
        : entry.first == QLatin1String("d") ? QStringLiteral("D")
        : entry.first == QLatin1String("total_loss") ? QStringLiteral("Total Loss") : entry.first;
    row.insert(QStringLiteral("label"), title);
    QVariantList values;
    for (const qreal value : entry.second) {
      values.push_back(value);
      flattened.push_back(value);
    }
    row.insert(QStringLiteral("values"), values);
    row.insert(QStringLiteral("steps"), sampleSteps.value(entry.first).toList());
    row.insert(QStringLiteral("epochs"), sampleEpochs.value(entry.first).toList());
    projected.push_back(row);
  }
  series_ = projected;
  names_ = std::move(names);
  setRatios(std::move(flattened));
}

QVariantList TrainingLossModel::ratios() const {
  QVariantList out;
  out.reserve(ratios_.size());
  for (const qreal value : ratios_) out.push_back(value);
  return out;
}

void TrainingLossModel::setCoordinates(QVariantList epochs, QVariantList steps) {
  epochs_ = std::move(epochs);
  steps_ = std::move(steps);
  emit countChanged();
}

// ---------------------------------------------------------------- 参数模型

TrainingProfileModel::TrainingProfileModel(QObject* parent) : QAbstractListModel(parent) {}

int TrainingProfileModel::rowCount(const QModelIndex& parent) const {
  return parent.isValid() ? 0 : items_.size();
}

QVariant TrainingProfileModel::data(const QModelIndex& index, int role) const {
  if (!index.isValid() || index.row() < 0 || index.row() >= items_.size()) return {};
  const Item& item = items_.at(index.row());
  switch (role) {
    case KeyRole: return item.key;
    case LabelRole: return item.label;
    case ValueRole: return item.value;
    case KindRole: return static_cast<int>(item.kind);
    case DefaultRole: return item.from_defaults;
    default: return {};
  }
}

QHash<int, QByteArray> TrainingProfileModel::roleNames() const {
  return {{KeyRole, "fieldKey"}, {LabelRole, "fieldLabel"}, {ValueRole, "fieldValue"},
          {KindRole, "fieldKind"}, {DefaultRole, "fromDefaults"}};
}

void TrainingProfileModel::setItems(QVector<Item> items) {
  beginResetModel();
  items_ = std::move(items);
  endResetModel();
  emit countChanged();
}

TrainingProfileModel::Item TrainingProfileModel::itemCopy(int row) const {
  return row >= 0 && row < items_.size() ? items_.at(row) : Item();
}

void TrainingProfileModel::setValueText(int row, const QString& value) {
  if (row < 0 || row >= items_.size() || items_.at(row).value == value) return;
  items_[row].value = value;
  emit dataChanged(index(row), index(row), {ValueRole});
}

// ---------------------------------------------------------------- 检查模型

TrainingCheckModel::TrainingCheckModel(QObject* parent) : QAbstractListModel(parent) {}

int TrainingCheckModel::rowCount(const QModelIndex& parent) const {
  return parent.isValid() ? 0 : items_.size();
}

QVariant TrainingCheckModel::data(const QModelIndex& index, int role) const {
  if (!index.isValid() || index.row() < 0 || index.row() >= items_.size()) return {};
  const Item& item = items_.at(index.row());
  switch (role) {
    case KindRole: return item.kind;
    case StateRole: return item.state;
    case DetailRole: return item.detail;
    case StateKindRole: return item.state_kind;
    default: return {};
  }
}

QHash<int, QByteArray> TrainingCheckModel::roleNames() const {
  return {{KindRole, "kindLabel"}, {StateRole, "stateLabel"}, {DetailRole, "detailLabel"},
          {StateKindRole, "stateKind"}};
}

void TrainingCheckModel::setItems(QVector<Item> items) {
  beginResetModel();
  items_ = std::move(items);
  endResetModel();
  emit countChanged();
}

// ---------------------------------------------------------------- 控制器

TrainingController::TrainingController(ServiceClient* client, I18nCatalog* i18n,
                                       QObject* parent)
    : QObject(parent), client_(client), i18n_(i18n) {
  loss_timer_.setSingleShot(true);
  loss_timer_.setInterval(2500);
  connect(&loss_timer_, &QTimer::timeout, this, &TrainingController::pollLoss);
  connect(this, &TrainingController::draftChanged, this,
          [this] { syncAnnotationEditing(); });
  if (client_) {
    connect(client_, &ServiceClient::projectOpened, this, [this] {
      syncAnnotationEditing(true);
      ++owner_generation_;
      setProductionReady(false);
      has_session_ = false;
      speaker_ready_ = false;
      resume_speaker_ = false;
      emit speakerSessionChanged();
      session_path_.clear();
      selected_task_ = -1;
      pending_task_id_ = client_->openedTrainingTaskId();
      progress_expanded_ = !pending_task_id_.isEmpty();
      busy_ = false;
      clearDetail();
      resetLossCharts();
      clearLoss();
      emit selectionChanged();
      if (active_) ensureSession();
    });
    connect(client_, &ServiceClient::trainingEvent, this, &TrainingController::applyEvent);
  }
  if (i18n_) {
    connect(i18n_, &I18nCatalog::languageChanged, this, [this] {
      refreshAnnotation();
      refreshProfileLabels();
      // 任务列表的 kind/status 标签在投影期本地化，切语言须重投影。
      if (!tasks_listing_.isEmpty()) applyTasks(tasks_listing_);
      emit snapshotChanged();
      emit stateChanged();
      emit selectionChanged();
      emit profileChanged();
    });
  }
}

TrainingController::~TrainingController() { syncAnnotationEditing(true); }

QString TrainingController::taskKindLabel(const QString& kind) const {
  if (!i18n_ || kind.isEmpty()) return kind;
  if (!is_known(kTaskKinds, int(std::size(kTaskKinds)), kind)) return kind;
  return i18n_->text(QStringLiteral("training.task.kind.") + kind);
}

QString TrainingController::taskStatusLabel(const QString& status) const {
  if (!i18n_ || status.isEmpty()) return status;
  if (!is_known(kTaskStatuses, int(std::size(kTaskStatuses)), status)) return status;
  return i18n_->text(QStringLiteral("training.task.status.") + status);
}

QString TrainingController::stageValue() const {
  if (!has_session_) return label_(QStringLiteral("flow.stage.not_loaded"));
  const QString label = selectedTaskProgressLabel();
  return label.isEmpty() ? label_(QStringLiteral("flow.stage.no_task")) : label;
}

QString TrainingController::stageMeta() const {
  if (!has_session_) return QString();
  QStringList parts;
  parts << QStringLiteral("SoVITS");
  const QString version = versionLabel();
  if (!version.isEmpty()) parts << version;
  if (!loss_text_.isEmpty()) parts << loss_text_;
  return parts.join(QStringLiteral(" · "));
}

int TrainingController::stageState() const {
  if (canCancel()) return 1;            // 有活动任务 = 进行中
  if (tasks_.count() > 0) return 0;     // 有历史任务 = 已完成过
  return 2;
}

QString TrainingController::label_(const QString& key) const {
  return i18n_ ? i18n_->text(key) : key;
}

void TrainingController::setActive(bool active) {
  if (active_ == active) return;
  active_ = active;
  if (!active_) {
    loss_timer_.stop();
    ++loss_generation_;
    chart_requests_.clear();
    loss_polling_ = false;
    emit selectionChanged();
    return;
  }
  if (!has_session_) ensureSession();
  else {
    if (!speaker_ready_) loadDraft();
    refreshWeightPolicy();
    reload();
    reloadWeights(true);
    pollLoss();
  }
}

void TrainingController::setLossVisible(bool visible) {
  if (loss_visible_ == visible) return;
  loss_visible_ = visible;
  if (visible) {
    reloadWeights(true);
    pollLoss();
  } else {
    loss_timer_.stop();
    ++loss_generation_;
    chart_requests_.clear();
    loss_polling_ = false;
    emit selectionChanged();
  }
}

void TrainingController::productionSpeakerChanged() {
  // The production picker already changed train.session. Reuse that selection
  // on return instead of reopening the project under its default speaker.
  ++owner_generation_;
  has_session_ = speaker_ready_ = false;
  resume_speaker_ = true;
  setProductionReady(false);
}

void TrainingController::retrySpeakerRead() {
  if (!active_ || speakerSessionReady() || error_code_.isEmpty()) return;
  error_code_.clear();
  error_detail_.clear();
  emit stateChanged();
  if (has_session_) loadDraft();
  else ensureSession();
}

void TrainingController::ensureSession() {
  if (!client_) return;
  const QString path = client_->openedPath();
  if (path.isEmpty()) {
    setProductionReady(false);
    has_session_ = false;
    emit snapshotChanged();
    return;
  }
  if (session_path_ == path && has_session_) return;
  session_path_ = path;
  const auto generation = owner_generation_;
  requestTraining(resume_speaker_ ? QStringLiteral("train.snapshot") : QStringLiteral("train.session.set_project"),
                  resume_speaker_ ? QVariantMap{} : QVariantMap{{QStringLiteral("path"), path}},
                  [this, generation](bool ok, const QVariantMap& payload, const QString& code,
                         const QVariantMap& params) {
                    if (generation != owner_generation_) return;
                    if (!ok) {
                      setError(code, params.value(I18nCatalog::errorParameter(code)).toString());
                      has_session_ = false;
                      emit snapshotChanged();
                      return;
                    }
                    resume_speaker_ = false;
                    applySnapshot(payload);
                    reload();
                    loadDraft();
                  });
}

QString TrainingController::projectMeta() const {
  return i18n_ ? i18n_->categoryLabel(project_category_) : project_category_;
}

void TrainingController::setProductionReady(bool ready) {
  if (production_ready_ == ready) return;
  production_ready_ = ready;
  emit productionReadyChanged();
}

void TrainingController::applyProductionStatus(const QVariantMap& status) {
  if (!has_session_ || !client_
      || QDir::fromNativeSeparators(text_of(status, "path")) != QDir::fromNativeSeparators(client_->openedPath())
      || text_of(status, "speaker_id") != speakerId()
      || text_of(status, "version") != version_ids_.value(version_index_)) return;
  setProductionReady(status.value(QStringLiteral("ready")).toBool());
}

void TrainingController::applySnapshot(const QVariantMap& snapshot) {
  has_session_ = !snapshot.isEmpty();
  const QVariantMap project = snapshot.value(QStringLiteral("project")).toMap();
  project_name_ = project.value(QStringLiteral("name")).toString();
  // 存内部码，展示名在 projectMeta() 里现算：切语言时 getter 会随 snapshotChanged
  // 重取，存翻译结果会让副标题钉在旧语言。
  project_category_ = project.value(QStringLiteral("category")).toString();

  speaker_labels_.clear();
  speaker_ids_.clear();
  const QVariantList speakers = snapshot.value(QStringLiteral("speakers")).toList();
  const QString current = snapshot.value(QStringLiteral("speaker_id")).toString();
  for (const QVariant& raw : speakers) {
    const QVariantMap row = raw.toMap();
    speaker_ids_ << row.value(QStringLiteral("id")).toString();
    speaker_labels_ << row.value(QStringLiteral("name")).toString();
  }
  speaker_index_ = speaker_ids_.indexOf(current);
  if (speaker_index_ < 0) speaker_index_ = speaker_ids_.isEmpty() ? -1 : 0;

  const QVariantMap version = snapshot.value(QStringLiteral("version")).toMap();
  version_labels_.clear();
  version_ids_.clear();
  for (const QString& item : version.value(QStringLiteral("available")).toStringList()) {
    version_ids_ << item;
    version_labels_ << item;
  }
  const auto selected = version.value(QStringLiteral("selected")).toString();
  if (!selected.isEmpty() && !version_ids_.contains(selected)) {
    version_ids_ << selected;
    version_labels_ << selected;
  }
  version_index_ = version_ids_.indexOf(selected);
  applyProductionStatus(snapshot.value(QStringLiteral("production")).toMap());

  const QVariantMap annotation = snapshot.value(QStringLiteral("annotation")).toMap();
  draft_audio_dir_ = annotation.value(QStringLiteral("audio_dir")).toString();
  draft_list_path_ = annotation.value(QStringLiteral("list_path")).toString();
  annotation_revision_ = annotation.value(QStringLiteral("input_revision")).toInt();
  annotation_ready_ = annotation.value(QStringLiteral("ready")).toBool();
  draft_dirty_ = false;  // 快照即权威：重新投影后草稿回到干净态
  refreshAnnotation();

  clearDetail();
  applyTasks(snapshot.value(QStringLiteral("tasks")).toMap());
  emit snapshotChanged();
  emit draftLoaded();
  emit draftChanged();
  emit stateChanged();
}

void TrainingController::applyTasks(const QVariantMap& listing) {
  const auto previous = tasks_.itemCopy(selected_task_);
  const auto version = versionLabel();
  const auto oldWeights = tasks_listing_.value("weight_tasks").toMap().value(version).toMap();
  const auto newWeights = listing.value("weight_tasks").toMap().value(version).toMap();
  if (!tasks_listing_.isEmpty() && !newWeights.isEmpty() && newWeights != oldWeights) {
    for (auto it = newWeights.cbegin(); it != newWeights.cend(); ++it) {
      if (it.value() != oldWeights.value(it.key())) {
        emit trainedInventoryChanged(speakerId(), version);
        break;
      }
    }
  }
  tasks_listing_ = listing;  // 切语言时据此重投影（label 依赖目录）
  syncLossCharts();
  QVector<TrainingTaskModel::Item> items;
  const QVariantList rows = listing.value(QStringLiteral("items")).toList();
  for (const QVariant& raw : rows) {
    const QVariantMap row = raw.toMap();
    TrainingTaskModel::Item item;
    item.task_id = row.value(QStringLiteral("task_id")).toString();
    item.kind = row.value(QStringLiteral("kind")).toString();
    item.status = row.value(QStringLiteral("status")).toString();
    item.kind_label = taskKindLabel(item.kind);
    item.status_label = taskStatusLabel(item.status);
    const auto progress = row.value(QStringLiteral("progress"));
    item.progress = item.kind == QLatin1String("asr") ? flow_progress(progress) : progress.toDouble();
    if (item.kind.startsWith(QLatin1String("dataset_")) || item.kind.endsWith(QLatin1String("_train")))
      item.progress_label = item.status_label;
    else if (item.progress >= 0.0)
      item.progress_label = QString::number(qRound(item.progress * 100)) + QStringLiteral("%");
    item.active = row.value(QStringLiteral("active")).toBool();
    item.updated = row.value(QStringLiteral("updated_at")).toString();
    items.push_back(item);
  }
  tasks_.setItems(std::move(items));
  selected_task_ = -1;
  for (int row = 0; row < tasks_.count(); ++row) {
    if (tasks_.itemCopy(row).task_id == (pending_task_id_.isEmpty() ? previous.task_id : pending_task_id_)) {
      selected_task_ = row;
      break;
    }
  }
  if (selected_task_ >= 0 && !pending_task_id_.isEmpty()) pending_task_id_.clear();
  if (selected_task_ < 0 && pending_task_id_.isEmpty() && tasks_.count() > 0) selected_task_ = 0;
  const auto current = tasks_.itemCopy(selected_task_);
  const bool selection_changed = current.task_id != previous.task_id || current.kind != previous.kind;
  if (selection_changed) { clearDetail(); clearLoss(); }
  else if (previous.active && !current.active) {
    ++loss_generation_;
    loss_polling_ = false;
  }
  emit selectionChanged();
  emit stateChanged();
  if (selection_changed && !lossTaskId().isEmpty()) {
    const auto chart = loss_charts_.value(lossTaskKind()).toMap();
    if (text_of(chart, "task_id") == lossTaskId()) applyLoss(chart);
  }
  reloadWeights();
}

void TrainingController::applyLoss(const QVariantMap& loss) {
  const QVariantMap series = loss.value(QStringLiteral("series")).toMap();
  const QStringList names = loss.value(QStringLiteral("series_names")).toStringList();
  loss_ready_ = loss.value(QStringLiteral("ready")).toBool();
  loss_polling_ = active_ && loss_visible_ && selectedTaskActive() && loss.value(QStringLiteral("polling")).toBool();
  loss_placeholder_code_ = loss.value(QStringLiteral("placeholder_code")).toString();
  loss_step_text_ = loss.value(QStringLiteral("latest_step")).toString();
  loss_epoch_text_ = loss.value(QStringLiteral("latest_epoch")).toString();
  loss_missing_series_ = loss.value(QStringLiteral("missing_series")).toStringList();
  loss_latest_.clear();
  QVector<QPair<QString, QVector<qreal>>> samples;
  if (loss_ready_) {
    for (const QString& name : names) {
      QVector<qreal> values;
      for (const QVariant& value : series.value(name).toList()) values.push_back(value.toDouble());
      samples.append(qMakePair(name, values));
    }
  }
  loss_.setSeries(std::move(samples), names,
                  loss.value(QStringLiteral("series_steps")).toMap(),
                  loss.value(QStringLiteral("series_epochs")).toMap());
  loss_.setCoordinates(loss.value(QStringLiteral("epochs")).toList(),
                       loss.value(QStringLiteral("steps")).toList());
  QStringList legend;
  for (const QVariant& value : loss_.series()) {
    const QVariantMap row = value.toMap();
    const QVariantList values = row.value(QStringLiteral("values")).toList();
    if (values.isEmpty()) continue;
    const QString name = row.value(QStringLiteral("name")).toString();
    const QString title = row.value(QStringLiteral("label")).toString();
    const QVariant latest = name == names.value(0) && !loss.value(QStringLiteral("latest")).isNull()
        ? loss.value(QStringLiteral("latest")) : values.last();
    const QString number = QString::number(latest.toDouble(), 'g', 15);
    loss_latest_.append(QVariantMap{{QStringLiteral("name"), name},
                                  {QStringLiteral("label"), title},
                                  {QStringLiteral("valueText"), number}});
    legend << title + QLatin1Char(' ') + number;
  }
  loss_text_ = legend.isEmpty() ? lossPlaceholder() : legend.join(QStringLiteral(" · "));
  emit selectionChanged();
}

QString TrainingController::lossTaskKind() const {
  const QString kind = tasks_.itemCopy(selected_task_).kind;
  return kind == QLatin1String("sovits_train") || kind == QLatin1String("gpt_train") ? kind : QString();
}

QString TrainingController::lossTaskId() const {
  return lossTaskKind().isEmpty() ? QString() : tasks_.itemCopy(selected_task_).task_id;
}

QString TrainingController::lossPlaceholder() const {
  if (lossTaskKind().isEmpty() || loss_ready_) return {};
  const QString code = loss_placeholder_code_.isEmpty()
      ? (selectedTaskActive() ? QStringLiteral("waiting_for_loss") : QStringLiteral("no_history_loss"))
      : loss_placeholder_code_;
  return i18n_ ? i18n_->message(code, {}) : code;
}

QString TrainingController::lossColumnsHint() const {
  if (loss_missing_series_.isEmpty()) return {};
  QStringList labels;
  for (const QString& name : loss_missing_series_)
    labels << (name == QLatin1String("g") ? QStringLiteral("G / CFM")
        : name == QLatin1String("d") ? QStringLiteral("D")
        : name == QLatin1String("total_loss") ? QStringLiteral("Total Loss") : name);
  return i18n_ ? i18n_->text(QStringLiteral("training.loss.missing_columns"),
      {{QStringLiteral("columns"), labels.join(QStringLiteral(", "))}}) : labels.join(QStringLiteral(", "));
}

void TrainingController::clearLoss() {
  ++loss_generation_;
  loss_ready_ = false;
  loss_polling_ = false;
  loss_text_.clear();
  loss_placeholder_code_.clear();
  loss_latest_.clear();
  loss_step_text_.clear();
  loss_epoch_text_.clear();
  loss_missing_series_.clear();
  loss_.setSeries({}, {});
  loss_.setCoordinates({}, {});
}

QString TrainingController::speakerLabel() const {
  return speaker_labels_.value(speaker_index_);
}

QString TrainingController::versionLabel() const {
  return version_labels_.value(version_index_);
}

QString TrainingController::speakerId() const {
  if (speaker_index_ < 0 || speaker_index_ >= speaker_ids_.size()) return {};
  return speaker_ids_.at(speaker_index_);
}

QString TrainingController::errorLabel() const {
  if (!i18n_ || error_code_.isEmpty()) return error_code_;
  return i18n_->message(error_code_, {{I18nCatalog::errorParameter(error_code_), error_detail_}});
}

bool TrainingController::canCancel() const {
  const auto item = tasks_.itemCopy(selected_task_);
  return item.active && !busy_;
}

bool TrainingController::hasActiveTask() const {
  for (int row = 0; row < tasks_.count(); ++row) {
    if (tasks_.itemCopy(row).active) return true;
  }
  return false;
}

bool TrainingController::canSubmitTraining() const {
  return has_session_ && !busy_;
}

void TrainingController::refreshDeviceOptions() {
  device_options_ = QStringList{QStringLiteral("Auto"), QStringLiteral("CPU")};
  device_selections_.clear();
  for (const auto& mode : {QStringLiteral("auto"), QStringLiteral("cpu")})
    device_selections_.append(QVariantMap{{QStringLiteral("mode"), mode}});
  const auto saved = device_state_.value(QStringLiteral("selection")).toMap();
  device_index_ = saved.value(QStringLiteral("mode")).toString() == QLatin1String("cpu") ? 1 : 0;
  for (const QVariant& raw : device_inventory_.value(QStringLiteral("devices")).toList()) {
    const auto row = raw.toMap();
    if (!row.value(QStringLiteral("verified")).toBool()) continue;
    QVariantMap selection{{QStringLiteral("mode"), QStringLiteral("cuda")},
      {QStringLiteral("device_id"), row.value(QStringLiteral("device_id"))},
      {QStringLiteral("cuda_index"), row.value(QStringLiteral("index"))},
      {QStringLiteral("inventory_fingerprint"), device_inventory_.value(QStringLiteral("fingerprint"))}};
    device_options_ << QStringLiteral("CUDA · ") + row.value(QStringLiteral("name")).toString();
    device_selections_.append(selection);
    if (selection.value(QStringLiteral("device_id")) == saved.value(QStringLiteral("device_id"))) device_index_ = device_options_.size()-1;
  }
  if (saved.value(QStringLiteral("mode")).toString() == QLatin1String("cuda") && device_index_ == 0) {
    device_options_ << QStringLiteral("CUDA · ") + saved.value(QStringLiteral("device_id")).toString();
    device_selections_.append(saved); device_index_ = device_options_.size()-1;
  }
}
void TrainingController::selectDevice(int index) {
  if (index < 0 || index >= device_selections_.size() || busy_) return;
  requestTraining(QStringLiteral("train.draft.save"),
    {{QStringLiteral("device_selection"), device_selections_.at(index)},
     {QStringLiteral("expected_device_revision"), device_state_.value(QStringLiteral("revision"))}},
    [this](bool ok, const QVariantMap& data, const QString& code, const QVariantMap& params) {
      if (!ok) { setError(code, params.value(QStringLiteral("detail")).toString()); return; }
      device_state_ = data.value(QStringLiteral("device")).toMap();
      if (!profile_edits_.contains("gpt_precision"))
        for (int row = 0; row < profile_.count(); ++row)
          if (profile_.itemCopy(row).key == "gpt_precision")
            profile_.setValueText(row, data.value("profile").toMap().value("gpt_precision").toString());
      refreshDeviceOptions(); emit profileChanged();
    });
}
void TrainingController::selectDataset(int index) {
  if (index < 0 || index >= dataset_ids_.size()) return;
  dataset_index_ = index; emit profileChanged();
}

void TrainingController::selectSpeaker(int index) {
  if (index < 0 || index >= speaker_ids_.size() || index == speaker_index_) return;
  syncAnnotationEditing(true);
  const auto generation = ++owner_generation_;
  const int previous = speaker_index_;
  speaker_ready_ = false;
  emit speakerSessionChanged();
  selected_task_ = -1;
  pending_task_id_.clear();
  progress_expanded_ = false;
  busy_ = false;
  clearDetail();
  resetLossCharts();
  clearLoss();
  emit selectionChanged();
  setProductionReady(false);
  speaker_index_ = index;
  emit snapshotChanged();
  requestTraining(QStringLiteral("train.session.select_speaker"),
                  {{QStringLiteral("speaker_id"), speakerId()}},
                  [this, generation, previous](bool ok, const QVariantMap& payload, const QString& code,
                         const QVariantMap& params) {
                    if (generation != owner_generation_) return;
                    if (!ok) {
                      speaker_index_ = previous;
                      setError(code, params.value(QStringLiteral("detail")).toString());
                      emit snapshotChanged();
                      loadDraft();
                      return;
                    }
                    applySnapshot(payload);
                    reload();
                    loadDraft();
                  });
}

void TrainingController::refreshPreselection(const QString& speaker) {
  if (!has_session_ || !client_ || client_->openedPath() != session_path_ || speaker != speakerId()) return;
  const auto generation = ++owner_generation_;
  selected_task_ = -1;
  pending_task_id_.clear();
  progress_expanded_ = false;
  busy_ = false;
  clearDetail();
  resetLossCharts();
  clearLoss();
  emit selectionChanged();
  setProductionReady(false);
  requestTraining(QStringLiteral("train.draft.get"), {},
                  [this, generation](bool ok, const QVariantMap& draft, const QString& code,
                         const QVariantMap& params) {
                    if (generation != owner_generation_) return;
                    if (!ok) {
                      setError(code, params.value(QStringLiteral("detail")).toString());
                      return;
                    }
                    const auto version = draft.value(QStringLiteral("selected_version")).toString();
                    if (!version.isEmpty() && !version_ids_.contains(version)) {
                      version_ids_ << version;
                      version_labels_ << version;
                    }
                    version_index_ = version_ids_.indexOf(version);
                    applyDraft(draft);
                    emit snapshotChanged();
                    requestTraining(QStringLiteral("train.snapshot"), {},
                        [this](bool ok, const QVariantMap& snapshot, const QString&, const QVariantMap&) {
                      if (ok) applyProductionStatus(snapshot.value(QStringLiteral("production")).toMap());
                    });
                    reload();
                  });
}

void TrainingController::showStageTask(const QString& stage) {
  if (stage != QLatin1String("format") && stage != QLatin1String("gpt") &&
      stage != QLatin1String("sovits")) return;
  const bool format = stage == QLatin1String("format");
  if (format && selectedTaskRawKind().startsWith(QLatin1String("dataset_"))) return;
  // Match the task already chosen for this version's chart, even after browsing older runs.
  const auto id = text_of(loss_charts_.value(stage + QStringLiteral("_train")).toMap(), "task_id");
  for (int row = 0; row < tasks_.count(); ++row) {
    const auto task = tasks_.itemCopy(row);
    if (format ? task.kind.startsWith(QLatin1String("dataset_")) : task.task_id == id) {
      selectTask(row);
      return;
    }
  }
}

void TrainingController::selectTask(int row) {
  if (row < 0 || row >= tasks_.count() || row == selected_task_) return;
  selected_task_ = row;
  pending_task_id_.clear();
  progress_expanded_ = false;
  clearDetail();
  clearLoss();
  emit selectionChanged();
  const auto chart = loss_charts_.value(lossTaskKind()).toMap();
  if (!lossTaskId().isEmpty() && text_of(chart, "task_id") == lossTaskId()) applyLoss(chart);
  loadDetail();
}

void TrainingController::followSubmittedTask(const QString& taskId) {
  if (taskId.isEmpty()) return;
  pending_task_id_ = taskId;
  progress_expanded_ = true;
  selected_task_ = -1;
  clearDetail(); clearLoss();
  emit selectionChanged();
  reload();
}

// 任务日志只回路径+大小（协议 §2 大负载纪律），尾部行由 C++ 就地读。
QStringList TrainingController::logTail(const QString& path, int limit) {
  if (path.isEmpty()) return {};
  // One tail per visible chart plus the selected task. Never retain logs for
  // the whole task history or re-read the last 64 KiB on every timer tick.
  if (!log_tails_.contains(path) && log_tails_.size() >= 3) {
    log_tails_.remove(log_tails_.constBegin().key());
  }
  auto& tail = log_tails_[path];
  QFile file(path);
  if (!file.open(QIODevice::ReadOnly)) return tail.lines.last(qMin<qsizetype>(limit, tail.lines.size()));
  const qint64 size = file.size();
  if (size < tail.offset || size - tail.offset > 64 * 1024) {
    tail.lines.clear();
    tail.offset = qMax<qint64>(0, size - 64 * 1024);
  }
  if (size > tail.offset && file.seek(tail.offset)) {
    const auto bytes = file.read(size - tail.offset);
    const auto end = bytes.lastIndexOf('\n') + 1;
    tail.offset += end;  // Leave a partially-written line for the next request.
    for (const QByteArray& line : bytes.left(end).split('\n')) {
      const QString text = QString::fromUtf8(line).trimmed();
      if (!text.isEmpty()) tail.lines.push_back(text);
    }
    while (tail.lines.size() > kDetailLogLines) tail.lines.removeFirst();
  }
  return tail.lines.last(qMin<qsizetype>(limit, tail.lines.size()));
}

void TrainingController::loadDraft() {
  if (!has_session_ || !client_) return;
  requestTraining(QStringLiteral("train.draft.get"), {},
                  [this](bool ok, const QVariantMap& payload, const QString& code,
                         const QVariantMap& params) {
                    if (!ok) {
                      setError(code, params.value(I18nCatalog::errorParameter(code)).toString());
                      return;
                    }
                    if (text_of(payload, "speaker_id") != speakerId()) return;
                    applyDraft(payload);
                    if (!speaker_ready_) {
                      speaker_ready_ = true;
                      emit speakerSessionChanged();
                    }
                  });
}

// 键顺序与类型都取自服务侧投影，前端不再抄一份 20 键常量表（会漂）。
void TrainingController::applyDraft(const QVariantMap& payload) {
  weight_policy_ = payload.value(QStringLiteral("weight_policy")).toMap();
  profile_version_ = payload.value(QStringLiteral("selected_version")).toString();
  device_state_ = payload.value(QStringLiteral("device")).toMap();
  refreshDeviceOptions();
  const auto savedInputs = payload.value("inputs").toMap();
  const QStringList context{session_path_, speakerId(), profile_version_, text_of(savedInputs, "audio_dir"),
                            text_of(savedInputs, "list_path"), text_of(payload, "input_revision")};
  const QString previousDataset = dataset_context_ == context ? dataset_ids_.value(dataset_index_) : QString();
  dataset_context_ = context;
  dataset_ids_ = QStringList{QString()};
  dataset_options_ = QStringList{label_(QStringLiteral("training.dataset_new"))};
  for (const QVariant& raw : payload.value(QStringLiteral("datasets")).toList()) {
    const auto row = raw.toMap(); const QString id = row.value(QStringLiteral("id")).toString();
    dataset_ids_ << id;
    dataset_options_ << row.value("label", id).toString() + QStringLiteral(" · ") + row.value(QStringLiteral("stages")).toStringList().join(QStringLiteral(" / "));
  }
  const int oldIndex = dataset_ids_.indexOf(previousDataset);
  dataset_index_ = qMax(0, oldIndex);
  const QVariantMap inputs = payload.value(QStringLiteral("inputs")).toMap();
  annotation_revision_ = payload.value(QStringLiteral("input_revision")).toInt();
  draft_experiment_ = inputs.value(QStringLiteral("experiment_name")).toString();
  draft_dirty_ = false;

  const QVariantMap profile = payload.value(QStringLiteral("profile")).toMap();
  const QStringList defaults = payload.value(QStringLiteral("defaults_applied")).toStringList();
  QVector<TrainingProfileModel::Item> items;
  for (auto it = profile.constBegin(); it != profile.constEnd(); ++it) {
    TrainingProfileModel::Item item;
    item.key = it.key();
    item.from_defaults = defaults.contains(it.key());
    const QVariant value = it.value();
    switch (value.typeId()) {
      case QMetaType::Bool:
        item.kind = TrainingProfileModel::Boolean;
        item.value = value.toBool() ? QStringLiteral("1") : QStringLiteral("0");
        break;
      case QMetaType::Int:
      case QMetaType::LongLong:
        item.kind = TrainingProfileModel::Integer;
        item.value = QString::number(value.toLongLong());
        break;
      case QMetaType::Double:
        item.kind = TrainingProfileModel::Number;
        item.value = QString::number(value.toDouble(), 'g', 6);
        break;
      default:
        item.kind = TrainingProfileModel::Text;
        item.value = value.isNull() ? QString() : value.toString();
        break;
    }
    items.push_back(item);
  }

  // 批大小由服务侧按实测显存算，前端只转述（null 档 = 自动）。
  const QVariantMap batch = payload.value(QStringLiteral("batch")).toMap();
  profile_batch_hint_.clear();
  if (i18n_ && !batch.isEmpty()) {
    const QString automatic = i18n_->text(QStringLiteral("training.batch_auto"));
    const QVariant sovits = batch.value(QStringLiteral("sovits"));
    const QVariant gpt = batch.value(QStringLiteral("gpt"));
    profile_batch_hint_ = i18n_->text(QStringLiteral("training.batch_hint"),
                                      {{QStringLiteral("sovits"),
                                        sovits.isNull() ? automatic : sovits.toString()},
                                       {QStringLiteral("gpt"),
                                        gpt.isNull() ? automatic : gpt.toString()}});
  }
  profile_.setItems(std::move(items));
  refreshProfileLabels();
  profile_edits_.clear();
  emit profileChanged();
  emit draftLoaded();
  emit draftChanged();
}

// 标签在 C++ 拼：QML 侧不允许做 "training.field." + key 的字符串拼接。
void TrainingController::refreshProfileLabels() {
  if (!i18n_) return;
  QVector<TrainingProfileModel::Item> items;
  for (int row = 0; row < profile_.count(); ++row) items.push_back(profile_.itemCopy(row));
  for (TrainingProfileModel::Item& item : items) {
    item.label = i18n_->text(QStringLiteral("training.field.") + item.key);
  }
  profile_.setItems(items);
}

QVariantList TrainingController::profileRows() const {
  QVariantList rows;
  for (int i=0; i<profile_.count(); ++i) {
    const auto field=profile_.itemCopy(i);
    rows.append(QVariantMap{{QStringLiteral("row"),i},{QStringLiteral("key"),field.key},
      {QStringLiteral("label"),field.label},{QStringLiteral("value"),field.value},{QStringLiteral("kind"),int(field.kind)}});
  }
  return rows;
}

void TrainingController::setProfileText(int row, const QString& value) {
  const auto item = profile_.itemCopy(row);
  if (item.key.isEmpty()) return;
  QVariant typed;
  if ((item.key == QLatin1String("batch_sovits") || item.key == QLatin1String("batch_gpt")) && value.trimmed().isEmpty()) {
    typed = QVariant();
  } else if (item.key == QLatin1String("batch_sovits") || item.key == QLatin1String("batch_gpt")) {
    bool ok = false; const int batch = value.trimmed().toInt(&ok);
    if (!ok || batch < 1) return;
    typed = batch;
  } else switch (item.kind) {
    case TrainingProfileModel::Integer: {
      bool ok = false;
      const long long number = value.trimmed().toLongLong(&ok);
      if (!ok) return;  // 类型不合就不改草稿，页面留原值
      typed = QVariant::fromValue(number);
      break;
    }
    case TrainingProfileModel::Number: {
      bool ok = false;
      const double number = value.trimmed().toDouble(&ok);
      if (!ok) return;
      typed = number;
      break;
    }
    case TrainingProfileModel::Boolean: {
      const QString text = value.trimmed();
      typed = !(text.isEmpty() || text == QLatin1String("0")
                || text.compare(QLatin1String("false"), Qt::CaseInsensitive) == 0);
      break;
    }
    case TrainingProfileModel::Text:
    default:
      typed = value.trimmed().isEmpty() ? QVariant() : QVariant(value.trimmed());
      break;
  }
  if (profile_edits_.contains(item.key) && profile_edits_.value(item.key) == typed) return;
  profile_edits_.insert(item.key, typed);
  profile_.setValueText(row, typed.isNull() ? QString() : typed.toString());
  emit profileChanged();
}

void TrainingController::toggleProfile(int row) {
  const auto item = profile_.itemCopy(row);
  if (item.key.isEmpty() || item.kind != TrainingProfileModel::Boolean) return;
  const bool current = profile_edits_.contains(item.key)
                           ? profile_edits_.value(item.key).toBool()
                           : item.value == QStringLiteral("1");
  profile_edits_.insert(item.key, !current);
  profile_.setValueText(row, !current ? QStringLiteral("1") : QStringLiteral("0"));
  emit profileChanged();
}

void TrainingController::revertProfile() {
  if (profile_edits_.isEmpty()) return;
  profile_edits_.clear();
  emit profileChanged();
  loadDraft();
}

void TrainingController::saveProfile() {
  saveProfileImpl({}, {});
}

void TrainingController::saveProfileForNavigation(SaveReply reply, NavigationOwnerCheck ownerCheck) {
  saveProfileImpl(std::move(reply), std::move(ownerCheck));
}

void TrainingController::saveProfileImpl(SaveReply reply, NavigationOwnerCheck ownerCheck) {
  if (reply) {
    if (profile_save_pending_) { reply(false, label_(QStringLiteral("navigation.save_pending"))); return; }
    if (ownerCheck && !ownerCheck()) { reply(false, label_(QStringLiteral("navigation.context_changed"))); return; }
    if (!profileDirty()) { reply(true, {}); return; }
    if (!client_ || client_->state() != QLatin1String("ready") || !canSaveProfile()) {
      reply(false, label_(QStringLiteral("navigation.save_unavailable"))); return;
    }
  }
  if (!canSaveProfile()) return;
  QVariantMap fields;
  for (auto it = profile_edits_.constBegin(); it != profile_edits_.constEnd(); ++it) {
    fields.insert(it.key(), it.value());
  }
  profile_save_pending_ = true;
  requestTraining(QStringLiteral("train.draft.save"),
                  {{QStringLiteral("speaker_id"), speakerId()},
                   {QStringLiteral("profile"),
                    QVariantMap{{QStringLiteral("version"), profile_version_},
                                {QStringLiteral("fields"), fields}}}},
                  [this, reply = std::move(reply), ownerCheck = std::move(ownerCheck)](bool ok, const QVariantMap& payload, const QString& code,
                         const QVariantMap& params) {
                    profile_save_pending_ = false;
                    if (reply && ownerCheck && !ownerCheck()) {
                      reply(false, label_(QStringLiteral("navigation.context_changed"))); return;
                    }
                    if (!ok) {
                      // 并发冲突：丢弃本地待写值并回捞权威投影，绝不静默覆盖；
                      // 原文件字节不动由服务侧的先验证后写入保证。
                      const bool conflict = code == QLatin1String("draft_conflict");
                      if (conflict) profile_edits_.clear();
                      setError(code, params.value(QStringLiteral("detail")).toString());
                      emit profileChanged();
                      emit stateChanged();
                      if (conflict) loadDraft();
                      if (reply) reply(false, errorLabel());
                      return;
                    }
                    applyDraft(payload);
                    if (i18n_) status_ = i18n_->text(QStringLiteral("training.draft_saved"));
                    emit stateChanged();
                    if (reply) reply(true, {});
                  });
}

void TrainingController::loadDetail() {
  const QString task_id = tasks_.itemCopy(selected_task_).task_id;
  if (task_id.isEmpty() || !client_) {
    clearDetail();
    return;
  }
  requestTraining(QStringLiteral("task.detail"), {{QStringLiteral("task_id"), task_id}},
                  [this, task_id](bool ok, const QVariantMap& payload, const QString& code,
                                  const QVariantMap& params) {
                    if (tasks_.itemCopy(selected_task_).task_id != task_id) return;
                    if (!ok) {
                      setError(code, params.value(QStringLiteral("detail")).toString());
                      return;
                    }
                    applyDetail(payload);
                  });
}

void TrainingController::applyDetail(const QVariantMap& detail) {
  detail_folder_ = QFileInfo(text_of(detail, "request_path")).absolutePath();
  detail_output_count_ = detail.value(QStringLiteral("outputs_count")).toInt();
  detail_task_id_ = text_of(detail, "task_id");
  progress_info_ = detail.value(QStringLiteral("progress_info")).toMap();
  detail_stage_ = text_of(detail, "stage");
  detail_message_ = text_of(detail, "message");
  detail_error_ = text_of(detail, "error");
  detail_current_file_ = text_of(detail, "current_file");
  detail_retry_ = detail.value(QStringLiteral("retry_enabled")).toBool();
  detail_resume_ = detail.value(QStringLiteral("resume_enabled")).toBool();
  detail_reverify_ = detail.value(QStringLiteral("reverify_enabled")).toBool();
  QStringList parts;
  const QVariantMap stats = detail.value(QStringLiteral("stats")).toMap();
  for (auto it = stats.constBegin(); it != stats.constEnd(); ++it) {
    if (it.value().typeId() == QMetaType::QVariantMap
        || it.value().typeId() == QMetaType::QVariantList) continue;
    parts << QStringLiteral("%1 %2").arg(it.key(), it.value().toString());
  }
  detail_stats_ = parts.join(QStringLiteral(" · "));
  detail_log_tail_ = logTail(detail.value(QStringLiteral("log")).toMap()
                                    .value(QStringLiteral("path")).toString(), kDetailLogLines);
  emit detailChanged();
  emit selectionChanged();
}

void TrainingController::clearDetail() {
  detail_folder_.clear(); detail_output_count_ = 0;
  detail_task_id_.clear();
  progress_info_.clear();
  detail_stage_.clear();
  detail_message_.clear();
  detail_error_.clear();
  detail_current_file_.clear();
  detail_stats_.clear();
  detail_log_tail_.clear();
  detail_retry_ = false;
  detail_resume_ = false;
  detail_reverify_ = false;
  confirm_pending_ = false;
  confirm_text_.clear();
  confirm_action_.clear();
  confirm_kind_.clear();
  confirm_version_.clear();
  emit detailChanged();
}

void TrainingController::requestRetry(bool confirm_fp16) {
  const QString task_id = tasks_.itemCopy(selected_task_).task_id;
  if (task_id.isEmpty()) return;
  busy_ = true;
  emit stateChanged();
  requestTraining(QStringLiteral("task.retry"),
                  {{QStringLiteral("task_id"), task_id},
                   {QStringLiteral("confirm_fp16"), confirm_fp16}},
                  [this](bool ok, const QVariantMap& payload, const QString& code,
                         const QVariantMap& params) {
                    busy_ = false;
                    emit stateChanged();
                    if (!ok) {
                      // V4 GPT FP16 风险：服务不回成文文案，只回码 + 参数，
                      // 确认面由客户端目录出字（协议 §2 本地化纪律）。
                      if (code == QLatin1String("confirm_required")) {
                        confirm_pending_ = true;
                        confirm_action_ = QStringLiteral("retry");
                        confirm_text_ = i18n_->text(
                            params.value(QStringLiteral("historical")).toBool()
                                ? QStringLiteral("training.confirm.historical")
                                : QStringLiteral("training.confirm.fp16"));
                        emit detailChanged();
                        return;
                      }
                      setError(code, params.value(QStringLiteral("detail")).toString());
                      return;
                    }
                    confirm_pending_ = false;
                    confirm_text_.clear();
                    followSubmittedTask(text_of(payload, "task_id"));
                  });
}

void TrainingController::retrySelected() {
  if (!canRetry() || busy_) return;
  requestRetry(false);
}

void TrainingController::reverifySelected() {
  const QString task_id = selectedTaskId();
  if (task_id.isEmpty() || task_id != detail_task_id_ || !canReverify() || busy_) return;
  detail_reverify_ = false;
  emit detailChanged();
  requestTraining(QStringLiteral("task.reverify"), {{QStringLiteral("task_id"), task_id}},
                  [this, task_id](bool ok, const QVariantMap&, const QString& code,
                                  const QVariantMap& params) {
                    if (task_id != selectedTaskId()) return;
                    if (ok) {
                      followSubmittedTask(task_id);
                    } else {
                      detail_reverify_ = true;
                      emit detailChanged();
                      setError(code, params.value(QStringLiteral("detail")).toString());
                    }
                  });
}

void TrainingController::resumeSelected() {
  const QString task_id = tasks_.itemCopy(selected_task_).task_id;
  if (task_id.isEmpty() || !canResume() || busy_) return;
  // epochs 缺省 = 草稿总轮数（服务侧取），续训不换版本。
  requestTraining(QStringLiteral("task.resume"), {{QStringLiteral("task_id"), task_id}},
                  [this](bool ok, const QVariantMap& payload, const QString& code,
                         const QVariantMap& params) {
                    if (!ok) {
                      setError(code, params.value(QStringLiteral("detail")).toString());
                      return;
                    }
                    followSubmittedTask(text_of(payload, "task_id"));
                  });
}

void TrainingController::acceptConfirm() {
  if (!confirm_pending_) return;
  const QString action = confirm_action_;
  const QString kind = confirm_kind_;
  const QString version = confirm_version_;
  confirm_pending_ = false;
  confirm_text_.clear();
  confirm_action_.clear();
  confirm_kind_.clear();
  confirm_version_.clear();
  emit detailChanged();
  if (action == QLatin1String("retry")) {
    requestRetry(true);
  } else if (action == QLatin1String("submit")) {
    requestSubmit(kind, version, true);
  }
}

void TrainingController::dismissConfirm() {
  if (!confirm_pending_) return;
  confirm_pending_ = false;
  confirm_text_.clear();
  confirm_action_.clear();
  confirm_kind_.clear();
  confirm_version_.clear();
  emit detailChanged();
}

QString TrainingController::selectedTaskProgressLabel() const {
  const auto item = tasks_.itemCopy(selected_task_);
  if (item.kind.endsWith(QLatin1String("_train"))) {
    const auto progress = progressSnapshot();
    const int total = progress.value(QStringLiteral("total_epochs")).toInt();
    if (total > 0 && progress.contains(QStringLiteral("completed_epochs")))
      return i18n_ ? i18n_->text(QStringLiteral("training.progress.epochs"),
          {{QStringLiteral("completed"), progress.value(QStringLiteral("completed_epochs"))},
           {QStringLiteral("total"), total}}) : QStringLiteral("Epoch %1 / %2")
          .arg(progress.value(QStringLiteral("completed_epochs")).toInt()).arg(total);
    return selectedTaskStatus();
  }
  if (item.kind.startsWith(QLatin1String("dataset_"))) return selectedTaskStatus();
  return item.progress_label.isEmpty() ? QStringLiteral("—") : item.progress_label;
}

void TrainingController::setProgressExpanded(bool expanded) {
  if (progress_expanded_ == expanded) return;
  progress_expanded_ = expanded;
  emit selectionChanged();
}

QVariantMap TrainingController::progressSnapshot() const {
  QVariantMap result = progress_info_;
  result.insert(QStringLiteral("kind"), selectedTaskRawKind());
  result.insert(QStringLiteral("status"), tasks_.itemCopy(selected_task_).status);
  result.insert(QStringLiteral("active"), selectedTaskActive());
  QVariantList completed = result.value(QStringLiteral("completed_epoch_ids")).toList();
  int lastCompleted = result.value(QStringLiteral("completed_epochs")).toInt();
  for (const QVariant& epoch : loss_.epochs()) {
    if (!completed.contains(epoch)) completed.append(epoch);
    lastCompleted = qMax(lastCompleted, epoch.toInt());
  }
  result.insert(QStringLiteral("completed_epoch_ids"), completed);
  if (!completed.isEmpty()) result.insert(QStringLiteral("completed_epochs"), lastCompleted);
  return result;
}

QString TrainingController::weightPolicySummary(const QString& kind) const {
  const QString mode = weight_policy_.value(QStringLiteral("mode")).toString();
  if (mode.isEmpty()) return label_(QStringLiteral("training.weights.legacy_summary"));
  const QString prefix = kind == QLatin1String("gpt_train") ? QStringLiteral("gpt") : QStringLiteral("sovits");
  int total = 0, every = 0;
  for (int row = 0; row < profile_.count(); ++row) {
    const auto field = profile_.itemCopy(row);
    if (field.key == prefix + QStringLiteral("_epochs")) total = field.value.toInt();
    else if (field.key == prefix + QStringLiteral("_save_every")) every = field.value.toInt();
  }
  QStringList selected;
  if (total > 0 && every > 0) {
    for (int index = 1; index <= 12 && qint64(index) * every < total; ++index)
      selected << QString::number(index * every);
    if ((total - 1) / every > 12) selected << QStringLiteral("…");
    selected << QString::number(total);
  }
  const QString epochs = selected.isEmpty() ? QStringLiteral("—") : selected.join(QStringLiteral(", "));
  return i18n_ ? i18n_->text(mode == QLatin1String("manual")
          ? QStringLiteral("training.weights.manual_summary") : QStringLiteral("training.weights.auto_summary"),
      {{QStringLiteral("epochs"), epochs}}) : epochs;
}

void TrainingController::refreshWeightPolicy() {
  if (!has_session_) return;
  requestTraining(QStringLiteral("train.draft.get"), {},
      [this](bool ok, const QVariantMap& payload, const QString&, const QVariantMap&) {
    if (!ok) return;
    weight_policy_ = payload.value(QStringLiteral("weight_policy")).toMap();
    emit profileChanged();
  });
}

void TrainingController::reloadWeights(bool refresh) {
  if (!active_ || !loss_visible_ || !has_session_) return;
  const auto targets = tasks_listing_.value("weight_tasks").toMap().value(version_ids_.value(version_index_)).toMap();
  for (const auto& kind : {QStringLiteral("sovits_train"), QStringLiteral("gpt_train")}) {
    const auto id = targets.value(kind).toString();
    auto current = weights_snapshot_.value(kind).toMap();
    if (id.isEmpty()) {
      if (weights_snapshot_.remove(kind)) emit weightsChanged();
      continue;
    }
    if (text_of(current, "task_id") == id) {
      if (!refresh || current.value("busy").toBool()) continue;
    } else {
      current = {{"task_id", id}};
    }
    current.insert("busy", true);
    weights_snapshot_.insert(kind, current);
    emit weightsChanged();
    requestTraining(QStringLiteral("task.weights.get"), {{"task_id", id}},
        [this, kind, id](bool ok, const QVariantMap& payload, const QString& code, const QVariantMap& params) {
      if (text_of(weights_snapshot_.value(kind).toMap(), "task_id") != id) return;
      auto result = ok ? payload : weights_snapshot_.value(kind).toMap();
      result.insert("busy", false);
      if (!ok) result.insert("error", i18n_ ? i18n_->message(code, params) : code);
      if (weight_check_edits_.contains(id)) result.insert("pending_keep_ids", weight_check_edits_.value(id));
      weights_snapshot_.insert(kind, result);
      emit weightsChanged();
    });
  }
}

void TrainingController::editWeightSelection(const QString& kind, const QVariantList& keepIds) {
  auto row = weights_snapshot_.value(kind).toMap();
  if (!row.value("can_filter").toBool()) return;
  weight_check_edits_.insert(text_of(row, "task_id"), keepIds);
  row.insert("pending_keep_ids", keepIds);
  weights_snapshot_.insert(kind, row);
  emit weightsChanged();
}

void TrainingController::retainWeights(const QString& kind, const QVariantList& keepIds) {
  auto current = weights_snapshot_.value(kind).toMap();
  const auto id = text_of(current, "task_id");
  if (id.isEmpty() || current.value("busy").toBool() || !current.value("can_filter").toBool()) return;
  current.insert("busy", true);
  weights_snapshot_.insert(kind, current);
  emit weightsChanged();
  requestTraining(QStringLiteral("task.weights.retain"),
      {{"task_id", id}, {"keep_ids", keepIds}, {"confirm_permanent_delete", true}},
      [this, kind, id](bool ok, const QVariantMap& payload, const QString& code, const QVariantMap& params) {
    if (text_of(weights_snapshot_.value(kind).toMap(), "task_id") != id) return;
    auto result = ok ? payload : weights_snapshot_.value(kind).toMap();
    result.insert("busy", false);
    if (!ok) result.insert("error", i18n_ ? i18n_->message(code, params) : code);
    else {
      weight_check_edits_.remove(id);
      emit trainedInventoryChanged(speakerId(), versionLabel());
    }
    weights_snapshot_.insert(kind, result);
    emit weightsChanged();
  });
}

QString TrainingController::selectedTaskKind() const {
  const auto item = tasks_.itemCopy(selected_task_);
  if (item.kind.isEmpty()) return QStringLiteral("—");
  return item.kind_label.isEmpty() ? item.kind : item.kind_label;
}

QString TrainingController::selectedTaskStatus() const {
  const auto item = tasks_.itemCopy(selected_task_);
  if (item.status.isEmpty()) return QStringLiteral("—");
  return item.status_label.isEmpty() ? item.status : item.status_label;
}

qreal TrainingController::selectedTaskProgress() const {
  const auto item = tasks_.itemCopy(selected_task_);
  if (item.kind.endsWith(QLatin1String("_train"))) {
    const auto progress = progressSnapshot();
    if (progress.contains("fraction")) return progress.value("fraction").toDouble();
    const int total = progress.value(QStringLiteral("total_epochs")).toInt();
    return total > 0 ? qBound(0., progress.value(QStringLiteral("completed_epochs")).toDouble() / total, 1.) : 0.;
  }
  if (item.kind.startsWith(QLatin1String("dataset_")))
    return progress_info_.value(QStringLiteral("fraction")).toDouble();
  return item.progress;
}

int TrainingController::selectedTaskSegments() const {
  const qreal value = selectedTaskProgress();
  return qBound(0, qRound(value * 16.0), 16);
}

bool TrainingController::selectedTaskActive() const {
  return tasks_.itemCopy(selected_task_).active;
}

void TrainingController::pollLoss() {
  if (!active_ || !loss_visible_ || !has_session_ || !client_) return;
  for (const QString& kind : loss_charts_.keys()) {
    const auto chart = loss_charts_.value(kind).toMap();
    if (chart_requests_.contains(kind) ||
        (!chart.value("active").toBool() && chart.value("fetched").toBool())) continue;
    const auto id = text_of(chart, "task_id");
    const auto request = ++next_chart_request_;
    chart_requests_.insert(kind, request);
    requestTraining(QStringLiteral("task.loss.get"), {{QStringLiteral("task_id"), id},
                    {QStringLiteral("cursor"), text_of(chart, "cursor")}},
        [this, kind, id, request](bool ok, const QVariantMap& payload, const QString& code, const QVariantMap& params) {
      if (chart_requests_.value(kind) != request) return;
      chart_requests_.remove(kind);
      auto updated = loss_charts_.value(kind).toMap();
      if (ok) {
        const auto offsets = payload.value("splice_from").toMap();
        for (auto it = payload.cbegin(); it != payload.cend(); ++it) {
          if (it.key() == "splice_from") continue;
          if (it.key() == "series" || it.key() == "series_steps" || it.key() == "series_epochs") {
            const auto changes = it.value().toMap();
            if (changes.isEmpty() && !text_of(payload, "cursor").isEmpty()) continue;
            auto fields = updated.value(it.key()).toMap();
            for (auto row = changes.cbegin(); row != changes.cend(); ++row) {
              auto values = fields.value(row.key()).toList();
              values.resize(offsets.value(row.key()).toInt());
              values.append(row.value().toList());
              fields.insert(row.key(), values);
            }
            updated.insert(it.key(), fields);
          } else {
            updated.insert(it.key(), it.value());
          }
        }
        updated.insert("log_tail", logTail(text_of(payload, "log_path"), 4));
      } else {
        updated.insert("placeholder_code", QStringLiteral("loss_read_failed"));
        updated.insert("error", i18n_ ? i18n_->message(code, params) : code);
      }
      const auto placeholder = text_of(updated, "placeholder_code");
      updated.insert("placeholder", i18n_ && !placeholder.isEmpty() ? i18n_->message(placeholder, {}) : placeholder);
      updated.insert("fetched", ok);
      if (updated.value("active").toBool() && !loss_timer_.isActive()) loss_timer_.start();
      if (updated == loss_charts_.value(kind).toMap() &&
          (lossTaskId() != id || loss_polling_ == updated.value("polling").toBool())) return;
      loss_charts_.insert(kind, updated);
      emit lossChartsChanged();
      if (lossTaskId() == id) {
        if (ok) progress_info_ = payload.value("progress_info").toMap();
        applyLoss(updated);
      }
    });
  }
}

void TrainingController::syncLossCharts() {
  const auto targets = tasks_listing_.value("loss_tasks").toMap().value(version_ids_.value(version_index_)).toMap();
  bool changed = false;
  for (const auto& kind : {QStringLiteral("sovits_train"), QStringLiteral("gpt_train")}) {
    const auto target = targets.value(kind).toMap();
    auto chart = loss_charts_.value(kind).toMap();
    if (text_of(target, "task_id") == text_of(chart, "task_id") &&
        text_of(target, "status") == text_of(chart, "status") &&
        text_of(target, "stage") == text_of(chart, "stage") &&
        target.value("validated") == chart.value("validated")) continue;
    chart_requests_.remove(kind);  // A terminal transition must read the writer's tail once more.
    if (target.isEmpty()) {
      loss_charts_.remove(kind);
    } else {
      if (text_of(target, "task_id") != text_of(chart, "task_id")) chart.clear();
      for (auto it = target.cbegin(); it != target.cend(); ++it) chart.insert(it.key(), it.value());
      chart.insert("fetched", false);
      loss_charts_.insert(kind, chart);
    }
    changed = true;
  }
  if (changed) {
    emit lossChartsChanged();
    pollLoss();
  }
}

void TrainingController::resetLossCharts() {
  loss_timer_.stop();
  chart_requests_.clear();
  loss_charts_.clear();
  log_tails_.clear();
  tasks_listing_.clear();
  weights_snapshot_.clear();
  emit weightsChanged();
  emit lossChartsChanged();
}

void TrainingController::refreshDevice() {
  if (!has_session_) return;
  requestTraining(QStringLiteral("train.device.refresh"), {},
                  [this](bool ok, const QVariantMap& payload, const QString& code,
                         const QVariantMap& params) {
                    Q_UNUSED(payload);
                    if (!ok) {
                      setError(code, params.value(QStringLiteral("detail")).toString());
                      return;
                    }
                    // 结果经 train.device.inventory 事件回推。
                    emit stateChanged();
                  });
}

void TrainingController::cancelSelected() {
  const auto item = tasks_.itemCopy(selected_task_);
  if (item.task_id.isEmpty() || !canCancel()) return;
  requestTraining(QStringLiteral("task.cancel"), {{QStringLiteral("task_id"), item.task_id}},
                  [this](bool ok, const QVariantMap& payload, const QString& code,
                         const QVariantMap& params) {
                    Q_UNUSED(payload);
                    if (!ok) {
                      setError(code, params.value(QStringLiteral("detail")).toString());
                      return;
                    }
                    reload();
                  });
}

void TrainingController::reload() {
  if (!has_session_ || !client_) return;
  requestTraining(QStringLiteral("task.list"), {},
                  [this](bool ok, const QVariantMap& payload, const QString& code,
                         const QVariantMap& params) {
                    if (!ok) {
                      setError(code, params.value(QStringLiteral("detail")).toString());
                      return;
                    }
                    const QString shown = tasks_.itemCopy(selected_task_).task_id;
                    applyTasks(payload);
                    if (tasks_.itemCopy(selected_task_).task_id != shown) loadDetail();
                    else if (!tasks_.itemCopy(selected_task_).task_id.isEmpty()) loadDetail();
                  });
}

void TrainingController::setDraftField(int field, const QString& value) {
  QString* target = nullptr;
  if (field == 0) target = &draft_audio_dir_;
  else if (field == 1) target = &draft_list_path_;
  else if (field == 2) target = &draft_experiment_;
  if (target == nullptr || *target == value) return;
  *target = value;
  draft_dirty_ = true;
  emit draftChanged();
  emit stateChanged();
}

void TrainingController::applyImportedAnnotation(const QVariantMap& snapshot) {
  if (text_of(snapshot.value(QStringLiteral("project")).toMap(), "speaker_id") != speakerId()) return;
  const auto imported = snapshot.value(QStringLiteral("imported")).toMap();
  annotation_revision_ = imported.value(QStringLiteral("input_revision")).toInt();
  annotation_ready_ = snapshot.value(QStringLiteral("ready")).toBool();
  draft_list_path_ = text_of(snapshot, "list_path");
  draft_audio_dir_ = text_of(snapshot, "audio_dir");
  refreshAnnotation();
  emit draftChanged();
  emit snapshotChanged();
}

void TrainingController::syncAnnotationEditing(bool clear) {
  if (!client_ || client_->state() != QLatin1String("ready")) return;
  QVariantMap scope = clear ? annotation_editing_scope_ : QVariantMap{
      {QStringLiteral("project_path"), session_path_},
      {QStringLiteral("project_id"), client_->openedProjectId()},
      {QStringLiteral("speaker_id"), speakerId()}};
  if (scope.isEmpty() || (!clear && (!has_session_ || speakerId().isEmpty()))) return;
  const bool editing = !clear && draft_dirty_;
  if (!clear && scope == annotation_editing_scope_ && editing == annotation_editing_) return;
  annotation_editing_scope_ = clear ? QVariantMap{} : scope;
  annotation_editing_ = editing;
  scope.insert(QStringLiteral("owner"), QStringLiteral("training"));
  scope.insert(QStringLiteral("editing"), editing);
  const auto generation = owner_generation_;
  QPointer<TrainingController> guard(this);
  client_->trainRequest(QStringLiteral("train.annotation.editing"), scope,
      [guard, generation](bool ok, const QVariantMap&, const QString& code, const QVariantMap& params) {
        if (guard && generation == guard->owner_generation_ && !ok)
          guard->setError(code, params.value(QStringLiteral("detail")).toString());
      });
}

void TrainingController::setAnnotationReady(bool value) {
  if (annotation_ready_ == value) return;
  annotation_ready_ = value;
  draft_dirty_ = true;
  refreshAnnotation();
  emit draftChanged();
  emit snapshotChanged();
  emit stateChanged();
}

void TrainingController::saveDraft() {
  saveDraftImpl({}, {});
}

void TrainingController::saveDraftForNavigation(SaveReply reply, NavigationOwnerCheck ownerCheck) {
  saveDraftImpl(std::move(reply), std::move(ownerCheck));
}

void TrainingController::saveDraftImpl(SaveReply reply, NavigationOwnerCheck ownerCheck) {
  if (reply) {
    if (draft_save_pending_) { reply(false, label_(QStringLiteral("navigation.save_pending"))); return; }
    if (ownerCheck && !ownerCheck()) { reply(false, label_(QStringLiteral("navigation.context_changed"))); return; }
    if (!draftDirty()) { reply(true, {}); return; }
    if (!client_ || client_->state() != QLatin1String("ready") || !canSaveDraft()) {
      reply(false, label_(QStringLiteral("navigation.save_unavailable"))); return;
    }
  }
  if (!canSaveDraft()) return;
  draft_save_pending_ = true;
  busy_ = true;
  emit stateChanged();
  QVariantMap inputs;
  inputs.insert(QStringLiteral("audio_dir"), draft_audio_dir_);
  inputs.insert(QStringLiteral("list_path"), draft_list_path_);
  inputs.insert(QStringLiteral("experiment_name"), draft_experiment_);
  inputs.insert(QStringLiteral("annotation_ready"), annotation_ready_);
  requestTraining(QStringLiteral("train.draft.save"),
                  {{QStringLiteral("speaker_id"), speakerId()},
                   {QStringLiteral("expected_input_revision"), annotation_revision_},
                   {QStringLiteral("inputs"), inputs}},
                  [this, reply = std::move(reply), ownerCheck = std::move(ownerCheck)](bool ok, const QVariantMap& draft, const QString& code,
                         const QVariantMap& params) {
                    draft_save_pending_ = false;
                    busy_ = false;
                    if (reply && ownerCheck && !ownerCheck()) {
                      emit stateChanged(); reply(false, label_(QStringLiteral("navigation.context_changed"))); return;
                    }
                    if (!ok) {
                      setError(code, params.value(QStringLiteral("detail")).toString());
                      emit stateChanged();
                      if (reply) reply(false, errorLabel());
                      return;
                    }
                    annotation_revision_ = draft.value(QStringLiteral("input_revision")).toInt();
                    draft_dirty_ = false;
                    if (i18n_) status_ = i18n_->text(QStringLiteral("training.draft_saved"));
                    emit draftChanged();
                    emit stateChanged();
                    if (reply) reply(true, {});
                  });
}

void TrainingController::submitWithDataset(const QString& kind, const QString& id) {
  if (!canSubmitTraining() || id.isEmpty()) return;
  auto index = dataset_ids_.indexOf(id);
  if (index < 1) {
    setError(QStringLiteral("submit_rejected"), tr("数据集已变化，请重新选择。"));
    return;
  }
  selectDataset(index);
  submitTraining(kind);
}

void TrainingController::submitTraining(const QString& kind) {
  requestSubmit(kind, version_ids_.value(version_index_), false);
}

void TrainingController::requestSubmit(const QString& kind, const QString& version,
                                       bool confirm_fp16) {
  if (!has_session_ || busy_ || kind.isEmpty()) return;
  busy_ = true;
  emit stateChanged();
  QVariantMap request{{QStringLiteral("kind"), kind},
                      {QStringLiteral("project_path"), session_path_},
                      {QStringLiteral("speaker_id"), speakerId()},
                      {QStringLiteral("gsv_version"), version},
                      {QStringLiteral("version"), version}};
  if (kind == QLatin1String("dataset_all")) selectDataset(0);
  request.insert(QStringLiteral("dataset_id"), dataset_ids_.value(dataset_index_));
  if (confirm_fp16) request.insert(QStringLiteral("confirm_fp16"), true);
  requestTraining(QStringLiteral("task.submit"), request,
                  [this, kind, version](bool ok, const QVariantMap& payload,
                                        const QString& code, const QVariantMap& params) {
                    busy_ = false;
                    if (!ok) {
                      if (code == QLatin1String("submit_rejected")) {
                        const auto matches = params.value("dataset_choices").toStringList();
                        if (!matches.isEmpty()) {
                          dataset_ids_ = QStringList{QString()} + matches;
                          dataset_options_ = QStringList{label_(QStringLiteral("training.dataset_new"))} + matches;
                          selectDataset(0);
                          emit stateChanged();
                          emit datasetSelectionRequired(kind, matches);
                          return;
                        }
                        selectDataset(0);
                      }
                      // V4 GPT FP16 风险门：服务只回 confirm_required，确认面由
                      // 客户端目录出字；确认后按同一 kind/version 带 flag 重发。
                      if (code == QLatin1String("confirm_required")) {
                        confirm_pending_ = true;
                        confirm_action_ = QStringLiteral("submit");
                        confirm_kind_ = kind;
                        confirm_version_ = version;
                        if (i18n_) {
                          confirm_text_ = i18n_->text(
                              params.value(QStringLiteral("historical")).toBool()
                                  ? QStringLiteral("training.confirm.historical")
                                  : QStringLiteral("training.confirm.fp16"));
                        }
                        emit detailChanged();
                        emit stateChanged();
                        return;
                      }
                      setError(code, params.value(QStringLiteral("detail")).toString());
                      emit stateChanged();
                      return;
                    }
                    if (i18n_) {
                      status_ = i18n_->text(QStringLiteral("training.submitted"),
                                            {{QStringLiteral("task"),
                                              payload.value(QStringLiteral("task_id")).toString()}});
                    }
                    error_code_.clear();
                    error_detail_.clear();
                    followSubmittedTask(text_of(payload, "task_id"));
                  });
}

QString TrainingController::label(const QString& key) const {
  return i18n_ ? i18n_->text(key) : key;
}

void TrainingController::refreshAnnotation() {
  if (!i18n_) return;
  annotation_text_ = i18n_->text(
      annotation_ready_ ? QStringLiteral("train.annotation.ready")
                        : QStringLiteral("train.annotation.pending"),
      {{QStringLiteral("revision"), annotation_revision_}});
}

void TrainingController::applyEvent(const QString& op, const QVariantMap& payload) {
  if (op == QLatin1String("flow.models.external.changed")) {
    applyProductionStatus(payload.value(QStringLiteral("production")).toMap());
    return;
  }
  if (op == QLatin1String("train.annotation.changed") || op == QLatin1String("train.annotation.error")) {
    if (!has_session_ || !client_
        || QDir::fromNativeSeparators(text_of(payload, "project_path")) != QDir::fromNativeSeparators(session_path_)
        || text_of(payload, "project_id") != client_->openedProjectId()
        || text_of(payload, "speaker_id") != speakerId()) return;
    if (op == QLatin1String("train.annotation.error")) {
      setError(QStringLiteral("annotation_invalid"), text_of(payload, "detail"));
      return;
    }
    if (text_of(payload, "application") != QLatin1String("applied") || draft_dirty_) return;
    const auto inputs = payload.value(QStringLiteral("inputs")).toMap();
    draft_audio_dir_ = text_of(inputs, "audio_dir");
    draft_list_path_ = text_of(inputs, "list_path");
    annotation_revision_ = payload.value(QStringLiteral("input_revision")).toInt();
    annotation_ready_ = payload.value(QStringLiteral("annotation_ready")).toBool();
    refreshAnnotation();
    emit draftChanged();
    emit snapshotChanged();
    return;
  }
  if (op == QLatin1String("task.changed")) {
    if (payload.contains(QStringLiteral("speaker_id")) &&
        (text_of(payload, "speaker_id") != speakerId() || text_of(payload, "project_id") != client_->openedProjectId())) return;
    if (payload.contains(QStringLiteral("production")))
      applyProductionStatus(payload.value(QStringLiteral("production")).toMap());
    // Native training emits many lines within one stage. task.log supplies text,
    // and the visible chart follows this task's records on its existing timer.
    const auto kind = text_of(payload, "training_kind");
    const auto chart = loss_charts_.value(kind).toMap();
    if (chart.value("active").toBool() && text_of(chart, "task_id") == text_of(payload, "task_id") &&
        text_of(chart, "status") == text_of(payload, "status") &&
        text_of(chart, "stage") == text_of(payload, "stage")) {
      if (selectedTaskId() == text_of(payload, "task_id") && payload.contains("training_progress")) {
        const auto progress = payload.value("training_progress").toMap();
        if (progress != progress_info_) {
          progress_info_ = progress;
          emit selectionChanged();
        }
      }
      return;
    }
    reload();
    return;
  }
  if (op == QLatin1String("task.log")) {
    if (text_of(payload, "task_id") != selectedTaskId()) return;
    // 服务发 message；旧客户端载荷用 line，兼容读取（先新后旧）。
    QString line = text_of(payload, "message");
    if (line.isEmpty()) line = text_of(payload, "line");
    if (!line.isEmpty()) {
      appendEvent(line);
      detail_log_tail_ << line;
      while (detail_log_tail_.size() > kDetailLogLines) detail_log_tail_.removeFirst();
      emit detailChanged();
    }
    return;
  }
  if (op == QLatin1String("train.device.inventory")) {
    const bool ready = text_of(payload, "state") == QLatin1String("ready");
    if (i18n_) {
      if (ready) {
        const QVariantMap inventory = payload.value(QStringLiteral("inventory")).toMap();
        device_inventory_ = inventory; refreshDeviceOptions(); emit profileChanged();
        const QVariantList devices = inventory.value(QStringLiteral("devices")).toList();
        int verified = 0;
        for (const QVariant& raw : devices) {
          if (raw.toMap().value(QStringLiteral("verified")).toBool()) ++verified;
        }
        device_text_ = i18n_->text(QStringLiteral("train.device.ready"),
                                   {{QStringLiteral("devices"), devices.size()},
                                    {QStringLiteral("verified"), verified}});
        gate_text_.clear();
      } else {
        device_text_ = text_of(payload, "detail");
        gate_text_ = i18n_->message(QStringLiteral("device_probe_failed"), {});
      }
    }
    appendEvent(QStringLiteral("device: ") + text_of(payload, "state"));
    emit snapshotChanged();
    return;
  }
}

void TrainingController::appendEvent(const QString& line) {
  event_lines_ << line;
  while (event_lines_.size() > kEventLines) event_lines_.removeFirst();
  event_text_ = event_lines_.join(QLatin1Char('\n'));
  emit stateChanged();
}

void TrainingController::setError(const QString& code, const QString& detail) {
  error_code_ = code;
  error_detail_ = detail;
  if (i18n_) status_ = i18n_->message(code, {{I18nCatalog::errorParameter(code), detail}});
  emit stateChanged();
}

void TrainingController::requestTraining(
    const QString& op, const QVariantMap& payload,
    std::function<void(bool, const QVariantMap&, const QString&, const QVariantMap&)> cb, int attempt) {
  if (!client_) return;
  const auto owner = owner_generation_;
  client_->trainRequest(op, payload,
                        [this, owner, cb, op, payload, attempt](bool ok, const QVariantMap& data, const QString& code,
                                   const QVariantMap& params) {
                          if (owner != owner_generation_) return;
                          // Only the speaker/bootstrap reads depend on global training defaults.
                          if (!ok && code == QLatin1String("settings_busy") && active_ &&
                              (op == QLatin1String("train.session.set_project") ||
                               op == QLatin1String("train.snapshot") || op == QLatin1String("train.draft.get"))) {
                            const int delay = ServiceClient::settingsRetryDelay(attempt);
                            if (delay) {
                              diagnostic(op, QStringLiteral("训练预设 settings_busy 第 %1 次重试，等待 %2 ms").arg(attempt+1).arg(delay));
                              QTimer::singleShot(delay, this, [this, owner, cb, op, payload, attempt] {
                                if (owner == owner_generation_ && active_)
                                  requestTraining(op, payload, cb, attempt + 1);
                              });
                              return;
                            }
                          }
                          if (ok && !error_code_.isEmpty()) {
                            error_code_.clear();
                            error_detail_.clear();
                          }
                          cb(ok, data, code, params);
                          emit stateChanged();
                        });
}

}  // namespace vocalis::app
