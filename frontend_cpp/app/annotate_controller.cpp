#include "app/annotate_controller.h"

#include <QFileInfo>
#include <QUrl>

#include "app/diagnostic.h"
#include "app/flow_text.h"
#include "app/i18n_catalog.h"
#include "app/playback_controller.h"

namespace vocalis::app {
namespace {

QString text_of(const QVariantMap& map, const char* key) {
  return map.value(QLatin1String(key)).toString();
}

// 任务状态 → 目录键（十种后端状态收敛成页面用得上的五档）。
QString status_key(const QString& status) {
  if (status == QLatin1String("succeeded")) return QStringLiteral("flow.task.succeeded");
  if (status == QLatin1String("partial")) return QStringLiteral("flow.task.partial");
  if (status == QLatin1String("failed") || status == QLatin1String("interrupted"))
    return QStringLiteral("flow.task.failed");
  if (status == QLatin1String("cancelled")) return QStringLiteral("flow.task.cancelled");
  if (status == QLatin1String("queued") || status == QLatin1String("preflighting")
      || status == QLatin1String("running") || status == QLatin1String("cancelling"))
    return QStringLiteral("flow.task.running");
  return QStringLiteral("flow.task.idle");
}

}  // namespace

// ------------------------------------------------------------------ 行模型

AnnotateRowModel::AnnotateRowModel(QObject* parent) : QAbstractListModel(parent) {}

int AnnotateRowModel::rowCount(const QModelIndex& parent) const {
  return parent.isValid() ? 0 : items_.size();
}

QVariant AnnotateRowModel::data(const QModelIndex& index, int role) const {
  if (!index.isValid() || index.row() < 0 || index.row() >= items_.size()) return {};
  const Item& item = items_.at(index.row());
  switch (role) {
    case ItemIdRole: return item.item_id;
    case NameRole: return item.name;
    case TextRole: return item.text;
    case StatusRole: return item.status;
    case StatusLabelRole: return item.status_label;
    case ReviewedRole: return item.reviewed;
    case PendingReviewRole: return item.pending_review;
    case DurationRole: return item.duration;
    case ErrorRole: return item.error;
    case FailedRole: return item.status == QLatin1String("failed");
    default: return {};
  }
}

QHash<int, QByteArray> AnnotateRowModel::roleNames() const {
  return {{ItemIdRole, "itemId"}, {NameRole, "nameLabel"}, {TextRole, "textLabel"},
          {StatusRole, "rawStatus"}, {StatusLabelRole, "statusLabel"},
          {ReviewedRole, "reviewed"}, {PendingReviewRole, "pendingReview"},
          {DurationRole, "durationLabel"}, {ErrorRole, "errorLabel"},
          {FailedRole, "failed"}};
}

void AnnotateRowModel::setItems(QVector<Item> items) {
  beginResetModel();
  items_ = std::move(items);
  endResetModel();
  emit countChanged();
}

AnnotateRowModel::Item AnnotateRowModel::itemCopy(int row) const {
  return row >= 0 && row < items_.size() ? items_.at(row) : Item();
}

// ------------------------------------------------------- 待复核过滤视图

AnnotatePendingModel::AnnotatePendingModel(QObject* parent)
    : QAbstractListModel(parent) {}

int AnnotatePendingModel::rowCount(const QModelIndex& parent) const {
  return parent.isValid() ? 0 : items_.size();
}

QVariant AnnotatePendingModel::data(const QModelIndex& index, int role) const {
  if (!index.isValid() || index.row() < 0 || index.row() >= items_.size()) return {};
  const Item& item = items_.at(index.row());
  switch (role) {
    case RowIndexRole: return item.row_index;
    case NameRole: return item.name;
    case DurationRole: return item.duration;
    default: return {};
  }
}

QHash<int, QByteArray> AnnotatePendingModel::roleNames() const {
  return {{RowIndexRole, "rowIndex"}, {NameRole, "nameLabel"},
          {DurationRole, "durationLabel"}};
}

void AnnotatePendingModel::setItems(QVector<Item> items) {
  beginResetModel();
  items_ = std::move(items);
  endResetModel();
  emit countChanged();
}

// ------------------------------------------------------------------ 控制器

AnnotateController::AnnotateController(ServiceClient* client, I18nCatalog* i18n,
                                       QObject* parent)
    : QObject(parent), client_(client), i18n_(i18n) {
  editor_ = new AnnotationReviewController(client_, i18n_, this);
  connect(editor_, &AnnotationReviewController::saved, this, [this] { reload(); });
  connect(editor_, &AnnotationReviewController::changed, this, &AnnotateController::stateChanged);
  if (client_) {
    connect(client_, &ServiceClient::projectOpened, this, [this] {
      asr_task_id_.clear();
      busy_ = asr_done_ = false;
      progress_ = -1.0;
      status_label_.clear();
      emit asrChanged();
      bindCanvasSpeaker({});
      if (active_) reload();
    });
    connect(client_, &ServiceClient::flowEvent, this, &AnnotateController::applyEvent);
    connect(client_, &ServiceClient::trainingEvent, this, &AnnotateController::applyEvent);
    connect(client_, &ServiceClient::toolsEvent, this, [this](const QString& op, const QVariantMap& payload) {
      const QString phase = text_of(payload, "phase");
      if (!active_ || !has_session_ || (phase != QLatin1String("selected") && phase != QLatin1String("done"))) return;
      if (op == QLatin1String("components.asr.models.changed")
          || (op == QLatin1String("tools.installer.state") && text_of(payload, "operation") == QLatin1String("asr_runtime")))
        readAsrSettings(true);
    });
  }
  waveform_timer_.setSingleShot(true);
  waveform_timer_.setInterval(120);
  connect(&waveform_timer_, &QTimer::timeout, this, [this] {
    // 先取副本：loadWaveform 会清空 pending id，直接传引用会拿到空串。
    const QString item_id = waveform_pending_id_;
    if (!item_id.isEmpty()) loadWaveform(item_id);
  });
  refreshStage();
  if (i18n_) {
    connect(i18n_, &I18nCatalog::languageChanged, this, [this] {
      refreshLabels();
      refreshStage();
      emit snapshotChanged();
      emit rowsChanged();
      emit asrChanged();
      emit asrSettingsChanged();
      emit stateChanged();
    });
  }
}

AnnotateController::~AnnotateController() = default;

PlaybackController* AnnotateController::player() {
  if (!player_) player_ = std::make_unique<PlaybackController>(this);
  return player_.get();
}

void AnnotateController::setActive(bool active) {
  if (active_ == active) return;
  active_ = active;
  if (active_ && applied_path_.isEmpty()) reload();
  if (!active_ && player_) player_->pause();
}

void AnnotateController::setCanvasMode(bool enabled) {
  if (canvas_mode_ == enabled) return;
  canvas_mode_ = enabled;
  applied_path_.clear();  // 离开概览后，普通标注页仍按原方式读取可编辑行与波形。
  if (active_) reload();
}

void AnnotateController::bindCanvasSpeaker(const QString& speaker) {
  if (!speaker.isEmpty() && speaker == snapshot_speaker_ && session_path_ == client_->openedPath()) return;
  ++context_generation_;
  has_session_ = !speaker.isEmpty();
  session_path_ = has_session_ ? client_->openedPath() : QString();
  session_pending_ = text_save_pending_ = asr_settings_save_pending_ = submitting_asr_ = false;
  dismissImport();
  ++candidate_generation_;
  candidate_rows_.clear(); candidate_revisions_.clear();
  candidate_context_.clear(); pending_candidate_context_.clear(); pending_candidate_revision_.clear();
  candidate_confirm_visible_ = candidate_busy_ = false;
  emit candidatesChanged();
  if (player_) player_->clear();
  peaks_path_.clear(); peaks_sha_.clear(); selected_waveform_id_.clear();
  emit waveformChanged();
  asr_settings_loaded_ = false;
  asr_settings_.clear(); saved_asr_settings_.clear(); asr_settings_error_.clear();
  emit asrSettingsChanged();
  error_code_.clear(); error_text_.clear(); exported_path_.clear();
  applySnapshot({});
  applied_path_.clear();
  loaded_ = false;
}

void AnnotateController::requestFlow(const QString& op, const QVariantMap& payload,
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

void AnnotateController::ensureSessionThen(std::function<void()> load) {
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
  requestFlow(QStringLiteral("train.session.set_project"), {{QStringLiteral("path"), path}},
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

void AnnotateController::reload() {
  ensureSessionThen([this] { loadRows(); });
}

void AnnotateController::loadRows() {
  requestFlow(QStringLiteral("flow.annotation.get"), {{QStringLiteral("summary_only"), canvas_mode_}},
              [this, canvas = canvas_mode_](bool ok, const QVariantMap& payload, const QString& code,
                     const QVariantMap& params) {
                if (canvas != canvas_mode_) return;
                if (!ok) {
                  setError(code, params.value(QStringLiteral("detail")).toString());
                  return;
                }
                error_code_.clear();
                error_text_.clear();
                applySnapshot(payload);
                loadCandidates();
                readAsrSettings(canvas_mode_);
              });
}

namespace {

// QML FileDialog 交回的是 url 字符串；本地路径换算留在 C++（QML 零 JS）。
QString local_path(const QString& value) {
  const QString text = value.trimmed();
  return text.startsWith(QLatin1String("file:")) ? QUrl(text).toLocalFile() : text;
}

}  // namespace

QString AnnotateController::statusText(const QString& status, bool reviewed) const {
  if (!i18n_) return status;
  if (status == QLatin1String("succeeded")) {
    return i18n_->text(reviewed ? QStringLiteral("flow.status.reviewed")
                                : QStringLiteral("flow.status.unreviewed"));
  }
  if (status == QLatin1String("failed")) return i18n_->text(QStringLiteral("flow.status.failed"));
  if (status == QLatin1String("skipped")) return i18n_->text(QStringLiteral("flow.status.skipped"));
  if (status.isEmpty()) return QStringLiteral("—");
  return i18n_->text(QStringLiteral("flow.status.pending"));
}

void AnnotateController::applySnapshot(const QVariantMap& payload) {
  loaded_ = true;
  const QString speaker = text_of(payload.value("project").toMap(), "speaker_id");
  if (snapshot_speaker_ != speaker || payload.isEmpty()) {
    draft_stash_.clear();
    text_draft_.clear();
    text_draft_base_.clear();
  }
  const QString keep_id = selected_row_ >= 0 ? rows_.itemCopy(selected_row_).item_id : QString();
  applied_path_ = client_ ? client_->openedPath() : QString();

  revision_ = text_of(payload, "revision");
  asr_done_ = false;
  list_path_ = text_of(payload, "list_path");
  audio_dir_ = text_of(payload, "audio_dir");
  const QVariantMap project = payload.value(QStringLiteral("project")).toMap();
  snapshot_speaker_ = text_of(project, "speaker_id");
  project_label_ = flow_identity(client_ ? client_->openedName()
                                         : project.value(QStringLiteral("name")).toString(),
                                 project.value(QStringLiteral("speaker_name")).toString());

  const QVariantMap stats = payload.value(QStringLiteral("stats")).toMap();
  total_ = stats.value(QStringLiteral("total")).toInt();
  succeeded_ = stats.value(QStringLiteral("succeeded")).toInt();
  failed_ = stats.value(QStringLiteral("failed")).toInt();
  pending_count_ = stats.value(QStringLiteral("unreviewed")).toInt();
  reviewed_count_ = stats.value(QStringLiteral("reviewed")).toInt();
  total_ms_ = stats.value(QStringLiteral("total_ms")).toInt();

  QVector<AnnotateRowModel::Item> items;
  const QVariantList rows = payload.value(QStringLiteral("rows")).toList();
  items.reserve(rows.size());
  for (const QVariant& raw : rows) {
    const QVariantMap row = raw.toMap();
    AnnotateRowModel::Item item;
    item.item_id = text_of(row, "item_id");
    item.name = text_of(row, "name");
    item.text = text_of(row, "text");
    item.status = text_of(row, "status");
    item.reviewed = row.value(QStringLiteral("reviewed")).toBool();
    item.error = text_of(row, "error");
    item.duration = flow_duration(row.value(QStringLiteral("duration_ms")).toInt());
    item.status_label = statusText(item.status, item.reviewed);
    item.pending_review = item.status == QLatin1String("succeeded") && !item.reviewed;
    items.push_back(item);
  }
  rows_.setItems(items);
  // 待复核过滤视图同步重建（flow.review 卡的模型侧过滤，见头注释）。
  QVector<AnnotatePendingModel::Item> pending;
  for (int i = 0; i < items.size(); ++i) {
    if (!items.at(i).pending_review) continue;
    AnnotatePendingModel::Item row;
    row.row_index = i;
    row.name = items.at(i).name;
    row.duration = items.at(i).duration;
    pending.push_back(row);
  }
  pending_rows_.setItems(std::move(pending));
  int index = keep_id.isEmpty() ? (items.isEmpty() ? -1 : 0) : -1;
  if (!keep_id.isEmpty()) {
    for (int i = 0; i < items.size(); ++i) {
      if (items.at(i).item_id == keep_id) {
        index = i;
        break;
      }
    }
    if (index < 0 && !items.isEmpty()) index = 0;
  }
  selected_row_ = index;
  if (index >= 0) {
    const auto& row = items.at(index);
    if (keep_id != row.item_id || text_draft_ == text_draft_base_) {
      text_draft_ = draft_stash_.contains(row.item_id) ? draft_stash_.take(row.item_id) : row.text;
      text_draft_base_ = row.text;
    }
  } else {
    text_draft_.clear();
    text_draft_base_.clear();
  }
  const QString next_waveform_id = index >= 0 ? items.at(index).item_id : QString();
  const bool need_waveform = index >= 0 && peaks_path_.isEmpty()
                             && selected_waveform_id_ != next_waveform_id;
  if (index >= 0) selected_waveform_id_ = next_waveform_id;
  // 待发请求仍指同一行时留着（投影不应吞掉还没回来的波形）；换行才丢弃。
  if (waveform_pending_id_ != next_waveform_id) {
    waveform_timer_.stop();
    waveform_pending_id_.clear();
  }

  const QVariantMap settings = payload.value(QStringLiteral("settings")).toMap();
  QString model = text_of(settings, "model_name");
  if (model.isEmpty()) model = text_of(settings, "model_size");
  model_label_ = settings.value(QStringLiteral("model_exists")).toBool()
                     ? (model.isEmpty() ? QStringLiteral("—") : model)
                     : (i18n_ ? i18n_->text(QStringLiteral("flow.model.missing"))
                              : QStringLiteral("model missing"));
  // The picker is a draft. Only a submitted ASR task changes the speaker's label.
  language_label_ = text_of(payload, "dataset_language");
  if (language_label_.isEmpty()) language_label_ = QStringLiteral("—");
  const QString device = text_of(settings, "device");
  device_label_ = device.isEmpty() ? QStringLiteral("—")
                                   : (i18n_ ? i18n_->text(QStringLiteral("flow.device.") + device)
                                            : device);
  output_label_ = list_path_.isEmpty()
                      ? (i18n_ ? i18n_->text(QStringLiteral("flow.output.none")) : QStringLiteral("—"))
                      : QFileInfo(list_path_).fileName();

  refreshLabels();

  const QVariantMap asr = payload.value(QStringLiteral("asr")).toMap();
  if (payload.value(QStringLiteral("busy")).toBool()) {
    if (!busy_ || !asr_task_id_.isEmpty()) status_label_ = label(QStringLiteral("flow.task.submitting"));
    asr_task_id_.clear();
    task_label_.clear();
    busy_ = true;
    progress_ = -1.0;
  } else if (!asr.isEmpty()) {
    applyAsrTask(asr);
  } else {
    asr_task_id_.clear();
    task_label_.clear();
    busy_ = false;
    progress_ = -1.0;
    status_label_ = i18n_ ? i18n_->text(QStringLiteral("flow.asr.idle")) : QStringLiteral("idle");
  }

  refreshStage();
  emit rowsChanged();
  emit selectionChanged();
  emit textDraftChanged();
  emit snapshotChanged();
  emit asrChanged();
  emit stateChanged();
  if (need_waveform && index >= 0) loadWaveform(items.at(index).item_id);
}

void AnnotateController::applyAsrTask(const QVariantMap& asr) {
  asr_task_id_ = text_of(asr, "task_id");
  task_label_ = asr_task_id_.left(10);
  const QString status = text_of(asr, "status");
  const QString stage = text_of(asr, "stage");
  asr_done_ = status == QLatin1String("succeeded") || status == QLatin1String("partial");
  busy_ = status == QLatin1String("queued") || status == QLatin1String("preflighting")
          || status == QLatin1String("running") || status == QLatin1String("cancelling");
  progress_ = flow_progress(asr.value(QStringLiteral("progress")));
  if (status == QLatin1String("running") && stage == QLatin1String("asr_model_load")) {
    status_label_ = label(QStringLiteral("flow.asr.model_preparing"));
  } else if (status == QLatin1String("running") && stage == QLatin1String("asr_transcribe")) {
    status_label_ = label(QStringLiteral("reference.asr.running"));
    if (progress_ >= 0) {
      const QVariantMap stats = asr.value(QStringLiteral("stats")).toMap();
      status_label_ += QStringLiteral(" %1/%2").arg(stats.value(QStringLiteral("processed")).toInt())
                                              .arg(stats.value(QStringLiteral("total")).toInt());
    }
  } else {
    status_label_ = label(QStringLiteral("training.task.status.") + status);
  }
}

void AnnotateController::refreshLabels() {
  const QString elapsed = flow_duration(total_ms_);
  if (!i18n_) {
    total_label_ = QStringLiteral("%1 / %2").arg(succeeded_).arg(total_);
    duration_label_ = elapsed;
    reviewed_label_ = QString::number(reviewed_count_);
    pending_label_ = QString::number(pending_count_);
    failed_label_ = QString::number(failed_);
    meta_label_ = QStringLiteral("%1 · %2").arg(model_label_, language_label_);
    return;
  }
  total_label_ = i18n_->text(QStringLiteral("flow.stat.recognized"),
                             {{QStringLiteral("done"), succeeded_},
                              {QStringLiteral("total"), total_}});
  duration_label_ = i18n_->text(QStringLiteral("flow.stat.duration"),
                                {{QStringLiteral("value"), elapsed}});
  reviewed_label_ = i18n_->text(QStringLiteral("flow.stat.reviewed"),
                                {{QStringLiteral("count"), reviewed_count_}});
  pending_label_ = i18n_->text(QStringLiteral("flow.stat.pending"),
                               {{QStringLiteral("count"), pending_count_}});
  failed_label_ = i18n_->text(QStringLiteral("flow.stat.failed"),
                              {{QStringLiteral("count"), failed_}});
  meta_label_ = i18n_->text(QStringLiteral("flow.meta.asr"),
                            {{QStringLiteral("model"), model_label_},
                             {QStringLiteral("language"), language_label_},
                             {QStringLiteral("duration"), elapsed}});
}

void AnnotateController::refreshStage() {
  if (!loaded_) {
    stage_value_ = i18n_ ? i18n_->text(QStringLiteral("flow.stage.not_loaded"))
                         : QStringLiteral("-");
    stage_meta_ = QString();
    return;
  }
  if (total_ <= 0) {
    stage_value_ = i18n_ ? i18n_->text(QStringLiteral("flow.stage.none")) : QStringLiteral("—");
    stage_meta_ = audio_dir_.isEmpty()
                      ? (i18n_ ? i18n_->text(QStringLiteral("flow.stage.pick_audio")) : QString())
                      : QFileInfo(audio_dir_).fileName();
    return;
  }
  stage_value_ = i18n_ ? i18n_->text(QStringLiteral("flow.stage.items"),
                                     {{QStringLiteral("count"), total_}})
                       : QString::number(total_);
  stage_meta_ = meta_label_;
}

int AnnotateController::stageState() const {
  if (busy_) return 1;                       // active
  if (total_ > 0) return 0;                  // done
  return 2;                                  // pending
}

int AnnotateController::segments() const { return flow_segments(progress_); }

bool AnnotateController::canRun() const {
  return client_ && client_->state() == QLatin1String("ready") && !busy_ && has_session_
         && !audio_dir_.isEmpty();
}

QString AnnotateController::selectedName() const { return rows_.itemCopy(selected_row_).name; }
QString AnnotateController::selectedText() const { return rows_.itemCopy(selected_row_).text; }
QString AnnotateController::selectedDuration() const {
  return rows_.itemCopy(selected_row_).duration;
}
QString AnnotateController::selectedStatus() const {
  const auto item = rows_.itemCopy(selected_row_);
  if (item.item_id.isEmpty()) return QStringLiteral("—");
  return statusText(item.status, item.reviewed);
}

bool AnnotateController::canSaveText() const {
  const auto item = rows_.itemCopy(selected_row_);
  return !item.item_id.isEmpty() && text_draft_ != item.text && !text_draft_.trimmed().isEmpty();
}

bool AnnotateController::textDirty() const {
  // 草稿袋非空（别的行还有没保存的编辑）也算脏；当前行按「草稿≠服务端文本」。
  if (!draft_stash_.isEmpty()) return true;
  const auto item = rows_.itemCopy(selected_row_);
  return !item.item_id.isEmpty() && text_draft_ != item.text;
}

QString AnnotateController::saveTextHint() const {
  // P1.4：禁用原因只报「改了但为空」——没改动时按钮空闲是正常态，不出字。
  const auto item = rows_.itemCopy(selected_row_);
  if (item.item_id.isEmpty() || !i18n_) return QString();
  if (text_draft_ != item.text && text_draft_.trimmed().isEmpty())
    return i18n_->text(QStringLiteral("annotate.hint.empty_text"));
  return QString();
}

void AnnotateController::setTextDraft(const QString& value) {
  if (text_draft_ == value) return;
  text_draft_ = value;
  emit textDraftChanged();
}

QString AnnotateController::count_text(int count) const {
  return i18n_ ? i18n_->text(QStringLiteral("flow.count.items"), {{QStringLiteral("count"), count}})
               : QString::number(count);
}

QString AnnotateController::reviewRatio() const {
  if (!i18n_ || total_ <= 0) return QStringLiteral("—");
  return i18n_->text(QStringLiteral("flow.ratio"), {{QStringLiteral("done"), pending_count_},
                                                    {QStringLiteral("total"), total_}});
}

void AnnotateController::selectRow(int row) {
  if (row < 0 || row >= rows_.count() || row == selected_row_) return;
  // P1.2：换行不丢编辑——脏草稿按 item_id 收进草稿袋，回切时原样恢复。
  const auto prev = rows_.itemCopy(selected_row_);
  if (!prev.item_id.isEmpty() && text_draft_ != prev.text)
    draft_stash_.insert(prev.item_id, text_draft_);
  const auto next = rows_.itemCopy(row);
  selected_row_ = row;
  // 回切恢复即出袋：编辑此时已进主草稿；袋里留旧值会在「改回原文+重载」时
  // 把过期编辑又倒回来（回归测试覆盖这条）。先 contains 再 take，
  // 区分「有条目且值为空串」与「没有条目」。
  const bool stashed = draft_stash_.contains(next.item_id);
  text_draft_ = stashed ? draft_stash_.take(next.item_id) : next.text;
  text_draft_base_ = next.text;
  peaks_path_.clear();
  peaks_sha_.clear();
  selected_waveform_id_ = next.item_id;
  emit selectionChanged();
  emit textDraftChanged();
  emit waveformChanged();
  scheduleWaveform(selected_waveform_id_);
}

void AnnotateController::scheduleWaveform(const QString& item_id) {
  if (item_id.isEmpty()) return;
  waveform_pending_id_ = item_id;
  waveform_timer_.start();
}

void AnnotateController::loadWaveform(const QString& item_id) {
  if (item_id.isEmpty()) return;
  waveform_timer_.stop();
  waveform_pending_id_.clear();
  requestFlow(QStringLiteral("flow.annotation.waveform"),
              {{QStringLiteral("item_id"), item_id}, {QStringLiteral("bins"), 512}},
              [this, item_id](bool ok, const QVariantMap& payload, const QString& code,
                              const QVariantMap& params) {
                if (!ok || rows_.itemCopy(selected_row_).item_id != item_id) {
                  if (!ok) setError(code, params.value(QStringLiteral("detail")).toString());
                  return;
                }
                const QVariantMap peaks = payload.value(QStringLiteral("peaks")).toMap();
                peaks_path_ = text_of(peaks, "path");
                peaks_sha_ = text_of(peaks, "sha256");
                if (player_) {
                  player_->load(item_id, text_of(payload, "audio_path"),
                                payload.value(QStringLiteral("duration_ms")).toInt());
                }
                emit waveformChanged();
              });
}

void AnnotateController::togglePlay() {
  if (player_) player_->toggle();
}

void AnnotateController::seekRatio(qreal ratio) {
  if (player_) player_->seekRatio(ratio);
}

void AnnotateController::saveDraftText() {
  saveDraftTextImpl({}, {});
}

void AnnotateController::saveDraftTextForNavigation(SaveReply reply, NavigationOwnerCheck ownerCheck) {
  saveDraftTextImpl(std::move(reply), std::move(ownerCheck));
}

void AnnotateController::saveDraftTextImpl(SaveReply reply, NavigationOwnerCheck ownerCheck) {
  if (reply) {
    if (text_save_pending_) { reply(false, label(QStringLiteral("navigation.save_pending"))); return; }
    if (ownerCheck && !ownerCheck()) { reply(false, label(QStringLiteral("navigation.context_changed"))); return; }
    if (!textDraftDirty()) { reply(true, {}); return; }
    if (!client_ || client_->state() != QLatin1String("ready") || !canSaveText()) {
      reply(false, label(QStringLiteral("navigation.save_unavailable"))); return;
    }
  }
  const auto item = rows_.itemCopy(selected_row_);
  if (item.item_id.isEmpty() || text_draft_.trimmed().isEmpty()) return;
  text_save_pending_ = true;
  const QString saved = text_draft_.trimmed();
  requestFlow(QStringLiteral("flow.annotation.review"),
              {{QStringLiteral("item_id"), item.item_id},
               {QStringLiteral("text"), saved}},
              [this, reply = std::move(reply), ownerCheck = std::move(ownerCheck),
               item_id = item.item_id, submitted = text_draft_, saved](bool ok, const QVariantMap& payload, const QString& code,
                     const QVariantMap& params) {
                text_save_pending_ = false;
                if (reply && ownerCheck && !ownerCheck()) {
                  reply(false, label(QStringLiteral("navigation.context_changed"))); return;
                }
                if (!ok) {
                  setError(code, params.value(QStringLiteral("detail")).toString());
                  emit stateChanged();
                  if (reply) reply(false, errorLabel());
                  return;
                }
                if (draft_stash_.value(item_id) == submitted) draft_stash_.remove(item_id);
                if (rows_.itemCopy(selected_row_).item_id == item_id) {
                  if (text_draft_ == submitted) text_draft_ = saved;
                  text_draft_base_ = saved;
                }
                applySnapshot(payload);
                if (reply) reply(true, {});
              });
}

void AnnotateController::confirmSelected() {
  const auto item = rows_.itemCopy(selected_row_);
  if (item.item_id.isEmpty()) return;
  requestFlow(QStringLiteral("flow.annotation.review"),
              {{QStringLiteral("item_id"), item.item_id},
               {QStringLiteral("reviewed"), !item.reviewed}},
              [this](bool ok, const QVariantMap& payload, const QString& code,
                     const QVariantMap& params) {
                if (!ok) {
                  setError(code, params.value(QStringLiteral("detail")).toString());
                  emit stateChanged();
                  return;
                }
                applySnapshot(payload);
              });
}

// ---------------------------------------------------- 导入 / 另存 / 候选采纳（M5-A）

void AnnotateController::previewImport(const QString& path, const QString& audioDir,
                                       const QString& speaker) {
  const QString source = local_path(path);
  if (!client_ || !has_session_ || source.isEmpty() || speaker.isEmpty() || import_busy_) return;
  const auto generation = ++import_generation_;
  const QString project = client_->openedProjectId();
  pending_import_.clear();
  import_busy_ = true;
  setError({}, {});
  emit importChanged();
  requestFlow(QStringLiteral("flow.annotation.import"),
              {{QStringLiteral("list_path"), source}, {QStringLiteral("preview_only"), true},
               {QStringLiteral("audio_dir"), audioDir},
               {QStringLiteral("project_id"), project}, {QStringLiteral("speaker_id"), speaker}},
              [this, generation, source, audioDir, project, speaker](bool ok, const QVariantMap& payload, const QString& code,
                     const QVariantMap& params) {
                if (generation != import_generation_) return;
                import_busy_ = false;
                emit importChanged();
                if (!ok) { setError(code, text_of(params, "detail")); return; }
                if (text_of(payload, "speaker_id") != speaker || text_of(payload, "project_id") != project) {
                  setError(QStringLiteral("annotation_conflict"), label(QStringLiteral("navigation.context_changed")));
                  return;
                }
                pending_import_ = payload;
                pending_import_.insert(QStringLiteral("list_path"), source);
                pending_import_.insert(QStringLiteral("audio_dir"), audioDir);
                emit importPrepared(pending_import_);
              });
}

void AnnotateController::confirmImport(const QString& sourceLabel, const QString& audioDirectory) {
  if (import_busy_ || audioDirectory.isEmpty()
      || !pending_import_.value(QStringLiteral("source_labels")).toStringList().contains(sourceLabel)) return;
  const auto generation = import_generation_;
  QVariantMap request;
  for (const char* key : {"list_path", "project_id", "speaker_id", "expected_revision", "input_revision"})
    request.insert(QLatin1String(key), pending_import_.value(QLatin1String(key)));
  request.insert(QStringLiteral("audio_dir"), audioDirectory);
  request.insert(QStringLiteral("use_selected_directory"), true);
  request.insert(QStringLiteral("source_labels"), QStringList{sourceLabel});
  request.insert(QStringLiteral("confirmed_mapping"), true);
  request.insert(QStringLiteral("activate"), true);
  request.insert(QStringLiteral("summary_only"), canvas_mode_);
  import_busy_ = true;
  emit importChanged();
  requestFlow(QStringLiteral("flow.annotation.import"), request,
              [this, generation](bool ok, const QVariantMap& result, const QString& code, const QVariantMap& params) {
                if (generation != import_generation_) return;
                import_busy_ = false;
                emit importChanged();
                if (!ok) { setError(code, text_of(params, "detail")); return; }
                pending_import_.clear();
                setError({}, {});
                applySnapshot(result);
                emit listImported(result);
              });
}

void AnnotateController::dismissImport() {
  ++import_generation_;
  pending_import_.clear();
  import_busy_ = false;
  emit importChanged();
}

void AnnotateController::exportList(const QString& destination) {
  const QString target = local_path(destination);
  if (!client_ || target.isEmpty() || revision_.isEmpty() || snapshot_speaker_.isEmpty()) return;
  requestFlow(QStringLiteral("flow.annotation.export"),
              {{QStringLiteral("destination"), target}, {QStringLiteral("revision"), revision_},
               {QStringLiteral("project_id"), client_->openedProjectId()},
               {QStringLiteral("speaker_id"), snapshot_speaker_}},
              [this](bool ok, const QVariantMap& payload, const QString& code,
                     const QVariantMap& params) {
                if (!ok) {
                  setError(code, params.value(QStringLiteral("detail")).toString());
                  emit stateChanged();
                  return;
                }
                exported_path_ = payload.value(QStringLiteral("path")).toString();
                emit snapshotChanged();
              });
}

void AnnotateController::loadCandidates() {
  if (!has_session_) return;
  const auto generation = ++candidate_generation_;
  QVariantMap context{{QStringLiteral("project_id"), client_->openedProjectId()},
                     {QStringLiteral("project_path"), client_->openedPath()},
                     {QStringLiteral("generation"), QVariant::fromValue(generation)}};
  requestFlow(QStringLiteral("flow.annotation.editor.candidates"), context,
              [this, generation, context](bool ok, const QVariantMap& payload, const QString& code,
                     const QVariantMap& params) {
                if(generation != candidate_generation_ || !client_
                    || client_->openedProjectId()!=context.value(QStringLiteral("project_id")).toString()
                    || client_->openedPath()!=context.value(QStringLiteral("project_path")).toString()) return;
                if (!ok) {
                  setError(code, params.value(QStringLiteral("detail")).toString());
                  emit stateChanged();
                  return;
                }
                candidate_context_=context;
                for(const char* field:{"speaker_id","expected_revision","input_revision"})
                  candidate_context_.insert(QLatin1String(field),payload.value(QLatin1String(field)));
                refreshCandidates(payload);
              });
}

// 候选行在 C++ 组好整句（QML 不拼字符串）：修订号 + 成功/失败/未处理计数。
void AnnotateController::refreshCandidates(const QVariantMap& payload) {
  candidate_rows_.clear();
  candidate_revisions_.clear();
  candidate_partial_.clear();
  for (const QVariant& raw : payload.value(QStringLiteral("items")).toList()) {
    const QVariantMap row = raw.toMap();
    const QString revision = row.value(QStringLiteral("revision")).toString();
    if (revision.isEmpty()) continue;
    const QVariantMap stats = row.value(QStringLiteral("stats")).toMap();
    QString label;
    if (i18n_) {
      label = i18n_->text(QStringLiteral("flow.candidate.row"),
                          {{QStringLiteral("revision"), revision.left(8)},
                           {QStringLiteral("succeeded"), stats.value(QStringLiteral("succeeded")).toInt()},
                           {QStringLiteral("failed"), stats.value(QStringLiteral("failed")).toInt()},
                           {QStringLiteral("pending"), stats.value(QStringLiteral("pending")).toInt()}});
    } else {
      label = revision;
    }
    candidate_rows_.push_back(label);
    candidate_revisions_.push_back(revision);
    candidate_partial_.push_back(stats.value(QStringLiteral("failed")).toInt()+stats.value(QStringLiteral("pending")).toInt()>0);
  }
  emit candidatesChanged();
}

void AnnotateController::adoptCandidateAt(int index) {
  const QString revision = candidate_revisions_.value(index);
  if (revision.isEmpty() || candidate_busy_ || candidate_context_.isEmpty()) return;
  pending_candidate_revision_=revision;
  pending_candidate_context_=candidate_context_;
  if(candidate_partial_.value(index)){candidate_confirm_visible_=true;emit candidatesChanged();return;}
  commitCandidateAdopt(false);
}
QString AnnotateController::candidateConfirmText() const {
  return i18n_ ? i18n_->text(QStringLiteral("annotation.editor.adopt_partial"),
      {{QStringLiteral("revision"),pending_candidate_revision_},
       {QStringLiteral("speaker"),pending_candidate_context_.value(QStringLiteral("speaker_id"))}}) : pending_candidate_revision_;
}
void AnnotateController::confirmCandidateAdopt(){if(candidate_confirm_visible_){candidate_confirm_visible_=false;commitCandidateAdopt(true);}}
void AnnotateController::cancelCandidateAdopt(){candidate_confirm_visible_=false;pending_candidate_revision_.clear();pending_candidate_context_.clear();emit candidatesChanged();}
void AnnotateController::openReview(){ensureSessionThen([this]{editor_->open();});}
void AnnotateController::openCandidateReviewAt(int index){const QString revision=candidate_revisions_.value(index);if(!revision.isEmpty())ensureSessionThen([this,revision]{editor_->open(revision);});}
void AnnotateController::commitCandidateAdopt(bool confirmed) {
  if(pending_candidate_revision_.isEmpty() || pending_candidate_context_.isEmpty()) return;
  QVariantMap frozen=pending_candidate_context_;
  frozen.insert(QStringLiteral("revision"),pending_candidate_revision_);
  frozen.insert(QStringLiteral("confirmed_partial"),confirmed);
  candidate_busy_=true;emit candidatesChanged();emit stateChanged();
  const auto generation=frozen.value(QStringLiteral("generation")).toULongLong();
  requestFlow(QStringLiteral("flow.annotation.editor.adopt"), frozen,
              [this,generation](bool ok, const QVariantMap&, const QString& code,
                     const QVariantMap& params) {
                if(generation!=pending_candidate_context_.value(QStringLiteral("generation")).toULongLong())return;
                if (!ok) {
                  candidate_busy_=false;emit candidatesChanged();
                  setError(code, params.value(QStringLiteral("detail")).toString());
                  emit stateChanged();
                  return;
                }
              });
}

void AnnotateController::runSavedAsr(const QVariantMap& settings) {
  if (busy()) return;
  submitting_asr_ = true;
  emit asrChanged();
  requestFlow(QStringLiteral("flow.annotation.get"), {{QStringLiteral("summary_only"), canvas_mode_}},
    [this, settings](bool ok, const QVariantMap& data, const QString& code, const QVariantMap& params) {
      submitting_asr_ = false;
      emit asrChanged();
      if (!ok) { setError(code, params.value(QStringLiteral("detail")).toString()); return; }
      applySnapshot(data); runAsr(settings);
    });
}

void AnnotateController::runAsr(const QVariantMap& settings) {
  if (!canRun()) return;
  busy_ = true;
  asr_done_ = false;
  asr_task_id_.clear();
  task_label_.clear();
  progress_ = -1.0;
  status_label_ = label(QStringLiteral("flow.task.submitting"));
  emit asrChanged();
  const auto request = settings.isEmpty() ? asrRequestSettings() : settings;
  diagnostic(QStringLiteral("flow.asr.start"), QStringLiteral("提交识别")
             + diagnosticAsrRoute(text_of(request, "model_id"), text_of(request, "device")));
  requestFlow(QStringLiteral("flow.asr.start"), request,
              [this](bool ok, const QVariantMap& payload, const QString& code,
                     const QVariantMap& params) {
                if (!ok) {
                  diagnostic(QStringLiteral("flow.asr.start"), QStringLiteral("提交失败"));
                  busy_ = false;
                  setError(code, params.value(I18nCatalog::errorParameter(code)).toString());
                  status_label_ = errorLabel();
                  emit asrChanged();
                  emit stateChanged();
                  return;
                }
                Q_UNUSED(payload);
              });
}

void AnnotateController::cancelAsr() {
  if (!busy_) return;
  requestFlow(QStringLiteral("flow.asr.cancel"), {},
              [this](bool ok, const QVariantMap& payload, const QString& code,
                     const QVariantMap& params) {
                if (!ok) {
                  setError(code, params.value(I18nCatalog::errorParameter(code)).toString());
                  emit stateChanged();
                  return;
                }
                if (!payload.value(QStringLiteral("cancelled")).toBool() || !asr_task_id_.isEmpty()) {
                  reload();
                  return;
                }
                busy_ = false;
                progress_ = -1.0;
                status_label_ = label(QStringLiteral("flow.task.cancelled"));
                emit asrChanged();
              });
}

void AnnotateController::loadAsrSettings() {
  readAsrSettings(false);
}

void AnnotateController::readAsrSettings(bool preserve_draft) {
  requestFlow(QStringLiteral("flow.asr.settings.get"), {},
              [this, preserve_draft](bool ok, const QVariantMap& payload, const QString& code,
                     const QVariantMap& params) {
                if (!ok) {
                  diagnostic(QStringLiteral("flow.asr.settings.get"), QStringLiteral("读取识别配置失败"));
                  asr_settings_error_ = code == QLatin1String("internal_error") && i18n_
                      ? i18n_->message(code, params) : params.value(QStringLiteral("detail")).toString();
                  if (asr_settings_error_.isEmpty()) asr_settings_error_ = code;
                  emit asrSettingsChanged();
                  return;
                }
                const auto draft = asr_settings_;
                const bool dirty = preserve_draft && asrSettingsDirty();
                applyAsrSettings(payload);
                if (dirty) setAsrSettings(draft);
                diagnostic(QStringLiteral("flow.asr.settings.get"), QStringLiteral("识别配置已就绪")
                           + diagnosticAsrRoute(text_of(asr_settings_, "model_id"), text_of(asr_settings_, "device")));
              });
}

void AnnotateController::revertAsrSettings() { loadAsrSettings(); }

void AnnotateController::applyAsrSettings(const QVariantMap& payload) {
  const QVariantMap settings = payload.value(QStringLiteral("settings")).toMap();
  saved_asr_settings_.clear();
  for (const auto* name : {"model_id", "language", "device", "compute_type", "gpu_index"}) {
    const QString key = QLatin1String(name);
    if (settings.contains(key)) saved_asr_settings_.insert(key, settings.value(key));
  }
  asr_settings_ = saved_asr_settings_;
  asr_settings_revision_ = payload.value(QStringLiteral("revision")).toInt();
  asr_settings_loaded_ = true;
  asr_settings_error_.clear();
  emit asrSettingsChanged();
}

bool AnnotateController::asrSettingsDirty() const {
  return asr_settings_loaded_ && asr_settings_ != saved_asr_settings_;
}

bool AnnotateController::canSaveAsrSettings() const {
  return asr_settings_loaded_ && asrSettingsDirty() && has_session_ && !busy_
         && !session_pending_ && client_
         && client_->state() == QLatin1String("ready");
}

void AnnotateController::setAsrSettings(const QVariantMap& settings) {
  if (!asr_settings_loaded_ || busy_ || asr_settings_ == settings) return;
  if (text_of(settings, "model_id") != text_of(asr_settings_, "model_id")
      || text_of(settings, "device") != text_of(asr_settings_, "device"))
    diagnostic(QStringLiteral("flow.asr.selection"), QStringLiteral("切换识别配置")
               + diagnosticAsrRoute(text_of(settings, "model_id"), text_of(settings, "device")));
  asr_settings_ = settings;
  emit asrSettingsChanged();
}

void AnnotateController::saveAsrSettings() {
  saveAsrSettingsImpl({}, {});
}

void AnnotateController::saveAsrSettingsForNavigation(SaveReply reply, NavigationOwnerCheck ownerCheck) {
  saveAsrSettingsImpl(std::move(reply), std::move(ownerCheck));
}

QVariantMap AnnotateController::asrRequestSettings() const {
  return asr_settings_;
}

void AnnotateController::saveAsrSettingsImpl(SaveReply reply, NavigationOwnerCheck ownerCheck) {
  if (reply) {
    if (asr_settings_save_pending_) { reply(false, label(QStringLiteral("navigation.save_pending"))); return; }
    if (ownerCheck && !ownerCheck()) { reply(false, label(QStringLiteral("navigation.context_changed"))); return; }
    if (!asrSettingsDirty()) { reply(true, {}); return; }
    if (!canSaveAsrSettings()) { reply(false, label(QStringLiteral("navigation.save_unavailable"))); return; }
  }
  if (!canSaveAsrSettings()) return;
  asr_settings_save_pending_ = true;
  requestFlow(QStringLiteral("flow.asr.settings.save"),
              {{QStringLiteral("expected_revision"), asr_settings_revision_},
               {QStringLiteral("settings"), asrRequestSettings()}},
              [this, reply = std::move(reply), ownerCheck = std::move(ownerCheck)](bool ok, const QVariantMap& payload, const QString& code,
                     const QVariantMap& params) {
                asr_settings_save_pending_ = false;
                if (reply && ownerCheck && !ownerCheck()) {
                  reply(false, label(QStringLiteral("navigation.context_changed"))); return;
                }
                if (!ok) {
                  asr_settings_error_ = code == QLatin1String("internal_error") && i18n_
                      ? i18n_->message(code, params) : params.value(QStringLiteral("detail")).toString();
                  if (asr_settings_error_.isEmpty()) asr_settings_error_ = code;
                  emit asrSettingsChanged();
                  if (reply) reply(false, asr_settings_error_);
                  return;
                }
                applyAsrSettings(payload);
                emit asrSettingsSaved();
                loadRows();
                if (reply) reply(true, {});
              });
}

void AnnotateController::applyEvent(const QString& op, const QVariantMap& payload) {
  if ((op.startsWith(QLatin1String("flow.asr.")) || op == QLatin1String("task.changed"))
      && payload.contains(QStringLiteral("speaker_id"))
      && (text_of(payload, "speaker_id") != snapshot_speaker_
          || text_of(payload, "project_id") != client_->openedProjectId())) return;
  if (op == QLatin1String("train.annotation.changed")) {
    if (!client_ || !has_session_
        || text_of(payload, "project_id") != client_->openedProjectId()
        || QFileInfo(text_of(payload, "project_path")).absoluteFilePath() != QFileInfo(client_->openedPath()).absoluteFilePath()
        || (!candidate_context_.isEmpty() && text_of(payload, "speaker_id") != text_of(candidate_context_, "speaker_id"))) return;
    if (canvas_mode_ && text_of(payload, "application") == QLatin1String("applied")
        && text_of(payload, "speaker_id") == snapshot_speaker_ && !editor_->busy()) reload();
    else loadCandidates();
    return;
  }
  if(op==QLatin1String("flow.annotation.editor.state")
      && payload.value(QStringLiteral("operation")).toString()==QLatin1String("adopt")) {
    for(const char* field:{"project_id","project_path","speaker_id","generation"})
      if(payload.value(QLatin1String(field))!=pending_candidate_context_.value(QLatin1String(field))) return;
    const QString phase=payload.value(QStringLiteral("phase")).toString();
    if(phase==QLatin1String("done")) {
      candidate_busy_=false;pending_candidate_revision_.clear();pending_candidate_context_.clear();emit candidatesChanged();emit stateChanged();
      if(payload.value(QStringLiteral("session_updated")).toBool()){reload();loadCandidates();}
    }else if(phase==QLatin1String("failed") || phase==QLatin1String("cancelled")) {
      candidate_busy_=false;emit candidatesChanged();
      setError(payload.value(QStringLiteral("error_code")).toString(),payload.value(QStringLiteral("detail")).toString());
      emit stateChanged();
    }
    return;
  }
  if (op == QLatin1String("flow.asr.progress")) {
    const int done = payload.value(QStringLiteral("processed")).toInt();
    const int total = payload.value(QStringLiteral("total")).toInt();
    // Inventory counts describe the input list; recognition has not begun.
    progress_ = -1.0;
    busy_ = true;
    status_label_ = i18n_ ? i18n_->text(QStringLiteral("flow.asr.inventory"),
                                        {{QStringLiteral("done"), done},
                                         {QStringLiteral("total"), total}})
                          : QStringLiteral("%1/%2").arg(done).arg(total);
    emit asrChanged();
    return;
  }
  if (op == QLatin1String("flow.asr.done")) {
    // This event acknowledges submission to TaskManager, not completion.
    busy_ = true;
    progress_ = -1.0;
    asr_task_id_ = text_of(payload, "task_id");
    task_label_ = asr_task_id_.left(10);
    status_label_ = i18n_ ? i18n_->text(QStringLiteral("flow.asr.running_task"))
                          : QStringLiteral("running");
    emit asrChanged();
    reload();
    return;
  }
  if (op == QLatin1String("flow.asr.failed")) {
    busy_ = false;
    progress_ = -1.0;
    setError(text_of(payload, "code"), text_of(payload, "detail"));
    status_label_ = errorLabel();
    emit asrChanged();
    emit stateChanged();
    return;
  }
  if (op == QLatin1String("task.changed")) {
    const QString task_id = text_of(payload, "task_id");
    if (task_id.isEmpty() || task_id != asr_task_id_) return;
    const QVariantMap asr = payload.value(QStringLiteral("dataset_asr")).toMap();
    if (text_of(asr, "task_id") == task_id) {
      const bool was_busy = busy_;
      applyAsrTask(asr);
      emit asrChanged();
      emit stateChanged();
      if (was_busy && !busy_) reload();
    } else {
      reload();
    }
  }
}

void AnnotateController::setError(const QString& code, const QString& detail) {
  error_code_ = code;
  error_text_ = detail;
  emit stateChanged();
}

QString AnnotateController::errorLabel() const {
  if (error_code_.isEmpty()) return QString();
  return i18n_ ? i18n_->message(error_code_, {{I18nCatalog::errorParameter(error_code_), error_text_}})
               : error_code_;
}

QString AnnotateController::statusKeyFor(const QString& status) { return status_key(status); }

QString AnnotateController::exportedPath() const { return exported_path_; }

QString AnnotateController::countLabel() const {
  if (!i18n_ || total_ <= 0) return QString();
  return i18n_->text(QStringLiteral("flow.asr.view_all"), {{QStringLiteral("count"), total_}});
}

QString AnnotateController::label(const QString& key) const {
  return i18n_ ? i18n_->text(key) : key;
}

}  // namespace vocalis::app
