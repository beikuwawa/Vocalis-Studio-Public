#include "app/manual_export_controller.h"

#include <QCryptographicHash>
#include <QFile>
#include <QDir>
#include <QPointer>

#include <cmath>

#include "app/i18n_catalog.h"

namespace vocalis::app {
namespace {

QString text_of(const QVariantMap& map, const char* key) {
  return map.value(QLatin1String(key)).toString();
}

int int_of(const QVariantMap& map, const char* key) {
  return map.value(QLatin1String(key)).toInt();
}

bool bool_of(const QVariantMap& map, const char* key) {
  return map.value(QLatin1String(key)).toBool();
}

QString failure_message(const QString& category, const QString& raw_error,
                        const QVariant& duration, bool prepare, I18nCatalog* i18n) {
  // Classification is the backend's validated decode/signal/loudness result.
  // Duration only chooses wording AFTER that stable category, as in Widgets.
  if (category != QLatin1String("valid_unmeasurable_loudness") || !i18n) return raw_error;
  bool valid_duration = false;
  const double seconds = duration.toDouble(&valid_duration);
  const bool short_audio = valid_duration && std::isfinite(seconds) && seconds > 0 && seconds < .4;
  const QString key = prepare
      ? short_audio ? QStringLiteral("preparation.remedy.short_prepare")
                    : QStringLiteral("preparation.remedy.valid_prepare")
      : short_audio ? QStringLiteral("preparation.remedy.short_export")
                    : QStringLiteral("preparation.remedy.valid_export");
  return i18n->text(key);
}

}  // namespace

ManualFailureModel::ManualFailureModel(QObject* parent) : QAbstractListModel(parent) {}

int ManualFailureModel::rowCount(const QModelIndex& parent) const {
  return parent.isValid() ? 0 : items_.size();
}

QVariant ManualFailureModel::data(const QModelIndex& index, int role) const {
  if (!index.isValid() || index.row() < 0 || index.row() >= items_.size()) return {};
  const Item& item = items_.at(index.row());
  switch (role) {
    case FailureIdRole: return item.failure_id;
    case FilenameRole: return item.filename;
    case CategoryRole: return item.category;
    case StatusRole: return item.status;
    case ErrorRole: return failure_message(item.category, item.error, item.source_duration, prepare_, i18n_);
    case RemediableRole: return item.remediable;
    case DurationRole: return item.duration;
    case TextRole: return item.text;
    default: return {};
  }
}

QHash<int, QByteArray> ManualFailureModel::roleNames() const {
  return {{FailureIdRole, "failureId"}, {FilenameRole, "filenameLabel"},
          {CategoryRole, "categoryLabel"}, {StatusRole, "statusLabel"},
          {ErrorRole, "errorLabel"}, {RemediableRole, "remediable"},
          {DurationRole, "durationLabel"}, {TextRole, "textLabel"}};
}

QString ManualFailureModel::failureIdAt(int row) const {
  if (row < 0 || row >= items_.size()) return QString();
  return items_.at(row).failure_id;
}

bool ManualFailureModel::remediableAt(int row) const {
  if (row < 0 || row >= items_.size()) return false;
  return items_.at(row).remediable;
}

void ManualFailureModel::setItems(QVector<Item> items) {
  beginResetModel();
  items_ = std::move(items);
  endResetModel();
  emit countChanged();
}

void ManualFailureModel::setDisplayContext(I18nCatalog* i18n, bool prepare) {
  if (i18n_ == i18n && prepare_ == prepare) return;
  i18n_ = i18n;
  prepare_ = prepare;
  retranslate();
}

void ManualFailureModel::retranslate() {
  if (!items_.isEmpty()) emit dataChanged(index(0, 0), index(items_.size() - 1, 0), {ErrorRole});
}

ManualExportController::ManualExportController(ServiceClient* client, I18nCatalog* i18n,
                                               QObject* parent)
    : QObject(parent), client_(client), i18n_(i18n) {
  items_.setDisplayContext(i18n_, prepareMode());
  if (client_) {
    connect(client_, &ServiceClient::toolsEvent, this,
            [this](const QString& op, const QVariantMap& payload) {
              if (!acceptsContext(payload)) return;
              if (op == QLatin1String("tools.manual.state")) applyEvent(payload);
              if (op == QLatin1String("tools.manual.prepared") && preparationContext()
                  && payload.value(QStringLiteral("state")).toString() == QLatin1String("ready"))
                emit preparationReady(payload);
            });
    connect(client_, &ServiceClient::projectOpened, this, [this] {
      if (preparationContext()) dismissPreparation();
      else { ++context_epoch_; resetDisplay(); }
    });
  }
  if (i18n_) {
    connect(i18n_, &I18nCatalog::languageChanged, this, [this] {
      items_.retranslate();
      emit stateChanged();
    });
  }
}

QString ManualExportController::summary() const {
  if (!i18n_) return QString();
  if (!has_project_) return i18n_->text(QStringLiteral("tools.manual.no_project"));
  if (!loaded_) return QString();
  if (total_ == 0) return i18n_->text(QStringLiteral("tools.manual.empty"));
  return i18n_->text(QStringLiteral("tools.manual.summary"),
                     {{QStringLiteral("count"), total_}});
}

QString ManualExportController::errorLabel() const {
  if (error_code_.isEmpty()) return QString();
  // 整份 params 交给目录插值（bad_params 要 {field}，迁移类要 {path}/{detail}）。
  return i18n_ ? i18n_->message(error_code_, error_params_) : error_code_;
}

QString ManualExportController::detailError() const {
  return failure_message(detail_category_, detail_error_, detail_duration_, prepareMode(), i18n_);
}

QString ManualExportController::previewStateText() const {
  if (!i18n_) return QString();
  if (!preview_ready_) return QString();
  if (!preview_accepted_) return i18n_->text(QStringLiteral("tools.manual.preview.rejected"));
  const QString key = QStringLiteral("tools.manual.loudness.") + loudness_status_;
  const QString text = i18n_->text(key);
  return text == key ? i18n_->text(QStringLiteral("tools.manual.preview.ready")) : text;
}

QString ManualExportController::measurementText() const {
  if (!preview_ready_ || !measured_valid_ || !i18n_) return QString();
  QVariantMap params;
  params.insert(QStringLiteral("gain"),
                QStringLiteral("%1 dB").arg(measured_gain_, 0, 'f', 1));
  params.insert(QStringLiteral("limiter"),
                measured_limiter_ ? i18n_->text(QStringLiteral("tools.manual.limiter.on"))
                                  : i18n_->text(QStringLiteral("tools.manual.limiter.off")));
  params.insert(QStringLiteral("peak"),
                QStringLiteral("%1 dBTP").arg(measured_peak_, 0, 'f', 1));
  return i18n_->text(QStringLiteral("tools.manual.measurement"), params);
}

void ManualExportController::setGain(double value) {
  if (value < -18.0) value = -18.0;
  if (value > 18.0) value = 18.0;
  if (qFuzzyCompare(gain_ + 1.0, value + 1.0)) return;
  gain_ = value;
  player_.clear();
  if (preparationContext()) context_.insert(QStringLiteral("preparation_id"), QString());
  preview_ready_ = false;  // 参数一变，旧试听立即作废（与旧对话框同语义）
  preview_path_.clear();
  loudness_status_.clear();
  measured_valid_ = false;
  emit paramsChanged();
  emit stateChanged();
  pushParams();
}

qreal ManualExportController::gainRatio() const { return (gain_ + 18.0) / 36.0; }

void ManualExportController::setGainFromRatio(qreal ratio) {
  const qreal clamped = ratio < 0.0 ? 0.0 : (ratio > 1.0 ? 1.0 : ratio);
  // The native slider is -180..180 in tenths of a dB; keep that UI precision.
  setGain(qRound((clamped * 36.0 - 18.0) * 10.0) / 10.0);
}

void ManualExportController::setLimiter(bool value) {
  if (limiter_ == value) return;
  limiter_ = value;
  player_.clear();
  if (preparationContext()) context_.insert(QStringLiteral("preparation_id"), QString());
  preview_ready_ = false;
  preview_path_.clear();
  loudness_status_.clear();
  measured_valid_ = false;
  emit paramsChanged();
  emit stateChanged();
  pushParams();
}

void ManualExportController::clearError() {
  if (error_code_.isEmpty()) return;
  error_code_.clear();
  error_detail_.clear();
  emit stateChanged();
}

void ManualExportController::setError(const QString& code, const QVariantMap& params) {
  error_code_ = code;
  error_detail_ = params.value(QStringLiteral("detail")).toString();
  error_params_ = params;
  emit stateChanged();
}

void ManualExportController::resetDisplay() {
  player_.clear();
  items_.setItems({});
  loaded_ = busy_ = preview_ready_ = preview_accepted_ = measured_valid_ = false;
  has_project_ = client_ && !client_->openedProjectId().isEmpty();
  total_ = 0;
  selected_ = -1;
  detail_filename_.clear(); detail_text_.clear(); detail_error_.clear();
  detail_category_.clear(); detail_duration_.clear();
  detail_destination_.clear(); settings_text_.clear();
  preview_path_.clear(); preview_sha256_.clear(); source_path_.clear(); source_sha256_.clear();
  loudness_status_.clear(); params_hash_.clear(); processing_identity_.clear();
  job_phase_.clear(); job_stage_.clear(); failures_.clear();
  gain_ = progress_ = 0;
  limiter_ = pending_exception_ = false;
  exported_count_ = 0;
  clearError();
  emit paramsChanged(); emit stateChanged();
}

bool ManualExportController::openPreparation(const QVariantMap& context) {
  if (!client_ || context.value(QStringLiteral("project_id")).toString() != client_->openedProjectId()
      || QDir::cleanPath(context.value(QStringLiteral("project_path")).toString()).compare(
          QDir::cleanPath(client_->openedPath()), Qt::CaseInsensitive) != 0
      || context.value(QStringLiteral("speaker_id")).toString().isEmpty()
      || context.value(QStringLiteral("scope")).toString() != client_->openedCategory()) return false;
  QVariantMap candidate = context;
  candidate.remove(QStringLiteral("generation"));
  candidate.remove(QStringLiteral("preparation_id"));
  QVariantMap existing = context_;
  existing.remove(QStringLiteral("generation"));
  existing.remove(QStringLiteral("preparation_id"));
  if (preparationContext() && candidate == existing) { emit openRequested(); return true; }
  if (busy_) return false;
  ++context_epoch_;
  resetDisplay();
  context_ = candidate;
  context_.insert(QStringLiteral("generation"), QVariant::fromValue<qulonglong>(context_epoch_));
  context_.insert(QStringLiteral("preparation_id"), QString());
  purpose_index_ = 1;
  items_.setDisplayContext(i18n_, prepareMode());
  emit stateChanged();
  emit openRequested();
  reload();
  return true;
}

void ManualExportController::dismissPreparation() {
  if (!preparationContext()) return;
  if (busy_) cancel();
  ++context_epoch_;
  context_.clear();
  resetDisplay();
  emit preparationClosed();
}

bool ManualExportController::acceptsContext(const QVariantMap& payload) const {
  if (!client_) return false;
  const QVariantMap incoming = payload.value(QStringLiteral("context")).toMap();
  if (context_.isEmpty()) return incoming.isEmpty()
      && (payload.value(QStringLiteral("project_id")).toString().isEmpty()
          || payload.value(QStringLiteral("project_id")).toString() == client_->openedProjectId());
  if (incoming.isEmpty() || client_->openedProjectId() != context_.value(QStringLiteral("project_id")).toString())
    return false;
  const char* keys[] = {"project_id", "speaker_id", "scope", "language", "item_id"};
  for (const char* key : keys)
    if (incoming.value(QLatin1String(key)).toString() != context_.value(QLatin1String(key)).toString()) return false;
  return incoming.value(QStringLiteral("generation")).toULongLong() == context_epoch_
      && QDir::cleanPath(incoming.value(QStringLiteral("project_path")).toString()).compare(
          QDir::cleanPath(client_->openedPath()), Qt::CaseInsensitive) == 0;
}

void ManualExportController::send(const QString& op, const QVariantMap& payload,
                                  ServiceClient::PackReply callback) {
  if (!client_) return;
  QVariantMap envelope = payload;
  envelope.insert(QStringLiteral("purpose"), purpose());
  if (preparationContext()) envelope.insert(QStringLiteral("context"), context_);
  const quint64 epoch = context_epoch_;
  const QString project = client_->openedProjectId();
  const QString path = client_->openedPath();
  const QString failure_id = payload.value(QStringLiteral("failure_id")).toString();
  QPointer<ManualExportController> guard(this);
  client_->toolsRequest(op, envelope,
      [guard, epoch, project, path, failure_id, callback = std::move(callback)](
          bool ok, const QVariantMap& result, const QString& code, const QVariantMap& params) {
        if (!guard || guard->context_epoch_ != epoch || !guard->client_
            || guard->client_->openedProjectId() != project || guard->client_->openedPath() != path) return;
        if (!failure_id.isEmpty() && failure_id != guard->items_.failureIdAt(guard->selected_)) return;
        if (ok && result.contains(QStringLiteral("context")) && !guard->acceptsContext(result)) return;
        if (callback) callback(ok, result, code, params);
      });
}

void ManualExportController::request(const QString& op, const QVariantMap& payload,
                                     bool busyGate) {
  if (!client_) return;
  if (busyGate && busy_) return;
  if (busyGate) {
    busy_ = true;
    emit stateChanged();
  }
  // 任务 D · M3：所有 tools.manual.* 请求统一带上当前用途，服务侧据此筛清单、
  // 决定预览走 prepare 还是 export、以及确认时是否写正式导出目录。
  QVariantMap envelope = payload;
  if (op.startsWith(QStringLiteral("tools.manual.")) &&
      !envelope.contains(QStringLiteral("purpose"))) {
    envelope.insert(QStringLiteral("purpose"), purpose());
  }
  const bool submits_job = op == QLatin1String("tools.manual.preview.start")
      || op == QLatin1String("tools.manual.prepare.confirm")
      || op == QLatin1String("tools.manual.export.start");
  send(op, envelope,
                        [this, busyGate, submits_job](bool ok, const QVariantMap& result,
                                         const QString& code, const QVariantMap& params) {
                          if (busyGate) busy_ = false;
                          if (!ok) {
                            busy_ = false;
                            setError(code, params);
                            return;
                          }
                          // A fast cache hit can deliver the terminal event before this acknowledgement.
                          if (submits_job && text_of(result, "status") != QLatin1String("started"))
                            busy_ = false;
                          if (result.contains(QStringLiteral("items"))) applyList(result);
                          if (result.contains(QStringLiteral("failure_id"))) {
                            applyDetails(result);
                          }
                          if (result.contains(QStringLiteral("conflict"))) {
                            if (bool_of(result, "conflict")) {
                              emit targetConflict(text_of(result, "target"));
                            } else {
                              // 无冲突就是「可以直接写」：旧对话框在这一步直接导出
                              // （manual_export_dialog.py:491-498,549-554）。之前这里
                              // 什么都不做，达标且目标不存在的首次导出点了没反应。
                              exportStart(pending_exception_, false);
                              return;
                            }
                          }
                          emit stateChanged();
                        });
}

void ManualExportController::pushParams() {
  const QString id = items_.failureIdAt(selected_);
  if (id.isEmpty() || !client_) return;
  // tools.manual.params.set 之前是零调用 op：服务侧校验过参数却没人发。
  // 回执的 settings_hash / processing_identity 用于面板显示身份摘要。
  send(QStringLiteral("tools.manual.params.set"),
      {{QStringLiteral("purpose"), purpose()},
       {QStringLiteral("failure_id"), id},
       {QStringLiteral("gain_db"), gain_},
       {QStringLiteral("limiter_enabled"), limiter_}},
      [this](bool ok, const QVariantMap& result, const QString& code,
             const QVariantMap& params) {
        if (!ok) {
          setError(code, params);
          return;
        }
        params_hash_ = text_of(result, "settings_hash");
        processing_identity_ = text_of(result, "processing_identity");
        emit stateChanged();
      });
}

bool ManualExportController::shaMatches(const QString& path,
                                        const QString& expected) const {
  if (expected.isEmpty()) return true;   // 没有期望值时不假装校验通过之外的语义
  QFile file(path);
  if (!file.open(QIODevice::ReadOnly)) return false;
  QCryptographicHash hash(QCryptographicHash::Sha256);
  if (!hash.addData(&file)) return false;
  return QString::fromUtf8(hash.result().toHex()) == expected;
}

void ManualExportController::playPreview() {
  if (!preview_ready_ || preview_path_.isEmpty()) return;
  if (!shaMatches(preview_path_, preview_sha256_)) {
    preview_ready_ = false;
    setError(QStringLiteral("tools_manual_preview_stale"),
             {{QStringLiteral("reason"), QStringLiteral("sha256")}});
    emit stateChanged();
    return;
  }
  player_.load(QStringLiteral("manual-preview"), preview_path_, 0);
  player_.play();
}

void ManualExportController::playSource() {
  if (source_path_.isEmpty()) return;
  if (!shaMatches(source_path_, source_sha256_)) {
    setError(QStringLiteral("tools_manual_preview_stale"),
             {{QStringLiteral("reason"), QStringLiteral("source_sha256")}});
    emit stateChanged();
    return;
  }
  player_.load(QStringLiteral("manual-source"), source_path_, 0);
  player_.play();
}

QStringList ManualExportController::purposeLabels() const {
  if (!i18n_) return {QStringLiteral("export"), QStringLiteral("prepare")};
  return {i18n_->text(QStringLiteral("tools.manual.purpose.export"), {}),
          i18n_->text(QStringLiteral("tools.manual.purpose.prepare"), {})};
}

void ManualExportController::setPurpose(int index) {
  if (index < 0 || index > 1 || index == purpose_index_ || preparationContext() || busy_) return;
  ++context_epoch_;
  purpose_index_ = index;
  items_.setDisplayContext(i18n_, prepareMode());
  preview_ready_ = false;
  preview_accepted_ = false;
  clearError();
  emit stateChanged();
  reload();   // 换模式后按新 purpose 重新拉清单
}

void ManualExportController::reload() {
  if (!client_) return;
  const bool slotDetails = preparationContext() && !text_of(context_, "item_id").isEmpty();
  QVariantMap query{{QStringLiteral("purpose"), purpose()}};
  if (slotDetails) query.insert(QStringLiteral("with_details"), true);
  send(QStringLiteral("tools.manual.list"),
                        query,
                        [this, slotDetails](bool ok, const QVariantMap& payload, const QString& code,
                               const QVariantMap& params) {
                          if (!ok) {
                            loaded_ = false;
                            has_project_ = true;
                            setError(code, params);
                            return;
                          }
                          applyList(payload);
                          emit stateChanged();
                          if (slotDetails) {
                            const auto job = payload.value(QStringLiteral("job_state")).toMap();
                            if (!job.isEmpty()) applyEvent(job);
                            return;
                          }
                          // 面板重开时回填最近一次作业状态（tools.manual.state
                          // 之前是零调用 op）。
                          send(QStringLiteral("tools.manual.state"), {},
                              [this](bool stateOk, const QVariantMap& state,
                                     const QString&, const QVariantMap&) {
                                if (stateOk && !state.isEmpty()) applyEvent(state);
                              });
                        });
}

void ManualExportController::applyList(const QVariantMap& payload) {
  const QString reason = text_of(payload, "reason");
  has_project_ = reason != QLatin1String("no_project");
  QVector<ManualFailureModel::Item> rows;
  const QVariantList list = payload.value(QStringLiteral("items")).toList();
  rows.reserve(list.size());
  for (const QVariant& raw : list) {
    const QVariantMap row = raw.toMap();
    ManualFailureModel::Item item;
    item.failure_id = text_of(row, "failure_id");
    item.filename = text_of(row, "filename");
    item.category = text_of(row, "category");
    item.status = text_of(row, "status");
    item.error = text_of(row, "error");
    item.text = text_of(row, "text");
    // 服务早就回报 remediable（manual_ops.py:177），旧对话框用它禁用不可补救项的
    // 按钮（manual_export_dialog.py:655）；之前投影里没有这一列，界面谁都点得动。
    item.remediable = bool_of(row, "remediable");
    // 时长列：服务端给秒数（缺失为 null），格式化放 C++，QML 不拼字符串。
    const QVariant duration = row.value(QStringLiteral("duration"));
    item.source_duration = duration;
    item.duration = duration.isNull() ? QString()
        : QStringLiteral("%1 s").arg(duration.toDouble(), 0, 'f', 3);
    rows.push_back(item);
  }
  items_.setItems(std::move(rows));
  total_ = int_of(payload, "count");
  loaded_ = true;
  if (selected_ >= items_.count()) selected_ = -1;
  if (payload.contains(QStringLiteral("details"))) {
    selected_ = items_.count() ? 0 : -1;
    applyDetails(payload.value(QStringLiteral("details")).toMap());
    return;
  }
  if (selected_ < 0 && items_.count() > 0) {
    // 自动选第一条：旧对话框打开即选中一行，右侧详情立即可见。
    selected_ = 0;
    const QString id = items_.failureIdAt(0);
    if (!id.isEmpty()) {
      send(QStringLiteral("tools.manual.details"),
                            {{QStringLiteral("failure_id"), id}},
                            [this](bool ok, const QVariantMap& result, const QString& code,
                                   const QVariantMap& params) {
                              if (ok) applyDetails(result);
                              else setError(code, params);
                              emit stateChanged();
                            });
    }
  }
}

void ManualExportController::applyDetails(const QVariantMap& payload) {
  detail_filename_ = text_of(payload, "filename");
  detail_text_ = text_of(payload, "text");
  detail_error_ = text_of(payload, "error");
  detail_category_ = text_of(payload, "category");
  detail_duration_ = payload.value(QStringLiteral("duration"));
  detail_destination_ = text_of(payload, "destination");
  // 对比播放：原编辑源与试听效果各带自己的 SHA，播放前逐条校验。
  source_sha256_ = text_of(payload, "source_sha256");
  source_path_ = text_of(payload, "source_path");
  const QVariantMap settings = payload.value(QStringLiteral("settings")).toMap();
  settings_text_ = i18n_
                       ? i18n_->text(QStringLiteral("tools.manual.settings_line"),
                                     {{QStringLiteral("lufs"),
                                       settings.value(QStringLiteral("target_lufs")).toString()},
                                      {QStringLiteral("peak"),
                                       settings.value(QStringLiteral("max_true_peak_dbtp")).toString()}})
                       : QString();
  emit stateChanged();
}

void ManualExportController::select(int row) {
  if (busy_ || row < 0 || row >= items_.count() || row == selected_) return;
  player_.clear();
  if (preparationContext()) context_.insert(QStringLiteral("preparation_id"), QString());
  selected_ = row;
  source_path_.clear();
  source_sha256_.clear();
  detail_filename_.clear();
  preview_ready_ = false;
  preview_path_.clear();
  measured_valid_ = false;
  loudness_status_.clear();
  job_phase_.clear();
  // 例外确认是「这一条」的决定，不能跟着选到下一条继续生效
  // （旧对话框按 failure_key 逐条记忆，manual_export_dialog.py:82-83,316-319）。
  pending_exception_ = false;
  emit stateChanged();
  const QString id = items_.failureIdAt(row);
  if (id.isEmpty() || !client_) return;
  send(QStringLiteral("tools.manual.details"),
                        {{QStringLiteral("failure_id"), id}},
                        [this](bool ok, const QVariantMap& result, const QString& code,
                               const QVariantMap& params) {
                          if (ok) applyDetails(result);
                          else setError(code, params);
                          emit stateChanged();
                        });
}

void ManualExportController::previewStart() {
  const QString id = items_.failureIdAt(selected_);
  if (id.isEmpty() || busy_) return;
  clearError();
  busy_ = true;
  if (!preparationContext() || player_.currentItemId() == QLatin1String("manual-preview"))
    player_.clear();
  if (preparationContext()) context_.insert(QStringLiteral("preparation_id"), QString());
  preview_ready_ = false;
  job_phase_ = QStringLiteral("generating_preview");
  progress_ = 0.0;
  job_stage_.clear();
  emit stateChanged();
  request(QStringLiteral("tools.manual.preview.start"),
          {{QStringLiteral("failure_id"), id},
           {QStringLiteral("gain_db"), gain_},
           {QStringLiteral("limiter_enabled"), limiter_}},
          false);
}

void ManualExportController::requestExport(bool exceptionConfirmed) {
  const QString id = items_.failureIdAt(selected_);
  if (id.isEmpty() || busy_) return;
  clearError();
  pending_exception_ = exceptionConfirmed;
  if (prepareMode()) {
    // prepare 模式不写正式导出目录，不需要 targets 覆盖确认，直接确认进音轨。
    exportStart(exceptionConfirmed, false);
    return;
  }
  request(QStringLiteral("tools.manual.targets"),
          {{QStringLiteral("failure_id"), id}}, false);
}

bool ManualExportController::pendingException() const { return pending_exception_; }

void ManualExportController::exportStart(bool exceptionConfirmed, bool replaceExisting) {
  const QString id = items_.failureIdAt(selected_);
  if (id.isEmpty() || busy_) return;
  clearError();
  busy_ = true;
  job_phase_ = QStringLiteral("running");
  progress_ = 0.0;
  job_stage_.clear();
  emit stateChanged();
  const QString targetOp = prepareMode()
      ? QStringLiteral("tools.manual.prepare.confirm")
      : QStringLiteral("tools.manual.export.start");
  request(targetOp,
          {{QStringLiteral("failure_id"), id},
           {QStringLiteral("exception_confirmed"), exceptionConfirmed},
           {QStringLiteral("replace_existing"), replaceExisting}},
          false);
}

void ManualExportController::confirmException() {
  const QString id = items_.failureIdAt(selected_);
  if (id.isEmpty() || busy_ || !client_) return;
  clearError();
  if (prepareMode()) {
    exportStart(true, false);
    return;
  }
  // 例外确认必须经服务端 build_manual_confirmation（manual_ops.py:276-294），
  // 之前 QML 直接 exportStart(true,false)，等于绕过确认记录的产生。
  send(QStringLiteral("tools.manual.confirm"),
                        {{QStringLiteral("failure_id"), id},
                         {QStringLiteral("exception_confirmed"), true}},
                        [this](bool ok, const QVariantMap&, const QString& code,
                               const QVariantMap& params) {
                          if (!ok) {
                            setError(code, params);
                            return;
                          }
                          exportStart(true, false);
                        });
}

void ManualExportController::cancel() {
  if (!client_) return;
  send(QStringLiteral("tools.manual.cancel"), {},
                        [](bool, const QVariantMap&, const QString&, const QVariantMap&) {});
}

void ManualExportController::applyEvent(const QVariantMap& payload) {
  if (!acceptsContext(payload)) return;
  if (preparationContext() && selected_ >= 0 && payload.contains(QStringLiteral("failure_id"))
      && text_of(payload, "failure_id") != items_.failureIdAt(selected_)) return;
  const QString phase = text_of(payload, "phase");
  if (phase == QLatin1String("running") || phase == QLatin1String("starting")) {
    job_phase_ = bool_of(payload, "preview") ? QStringLiteral("generating_preview") : QStringLiteral("running");
    busy_ = true;
    if (payload.contains(QStringLiteral("ratio"))) progress_ = payload.value(QStringLiteral("ratio")).toDouble();
    job_stage_ = text_of(payload, "stage");
    emit stateChanged();
    return;
  }
  if (phase == QLatin1String("preview_ready")) {
    if (preparationContext()) {
      if (!qFuzzyIsNull(payload.value(QStringLiteral("requested_gain_db")).toDouble() - gain_)
          || bool_of(payload, "limiter_enabled") != limiter_) {
        busy_ = false;
        preview_ready_ = false;
        preview_path_.clear();
        job_phase_.clear();
        job_stage_.clear();
        emit stateChanged();
        return;
      }
      const QString preparation = text_of(payload, "preparation_id");
      if (preparation.isEmpty()) {
        busy_ = false;
        setError(QStringLiteral("tools_manual_preview_stale"), {{QStringLiteral("reason"), QStringLiteral("preparation_id")}});
        return;
      }
      context_.insert(QStringLiteral("preparation_id"), preparation);
    }
    busy_ = false;
    preview_ready_ = true;
    preview_path_ = text_of(payload, "preview_path");
    preview_sha256_ = text_of(payload, "preview_sha256");
    loudness_status_ = text_of(payload, "loudness_status");
    preview_accepted_ = bool_of(payload, "accepted");
    measured_lufs_ = payload.value(QStringLiteral("integrated_lufs")).toDouble();
    measured_peak_ = payload.value(QStringLiteral("true_peak_dbtp")).toDouble();
    measured_gain_ = payload.value(QStringLiteral("requested_gain_db")).toDouble();
    measured_limiter_ = bool_of(payload, "limiter_enabled");
    measured_valid_ = payload.contains(QStringLiteral("true_peak_dbtp"));
    job_phase_ = QStringLiteral("preview_ready");
    progress_ = 1.0;
    job_stage_.clear();
    // preview_sha256 以前有值但没人校验：文件被换掉/写坏时界面仍会
    // 当作有效试听播放并允许导出。这里先核对内容摘要再交给播放器。
    if (!shaMatches(preview_path_, preview_sha256_)) {
      preview_ready_ = false;
      preview_path_.clear();
      setError(QStringLiteral("tools_manual_preview_stale"),
               {{QStringLiteral("reason"), QStringLiteral("sha256")}});
      emit stateChanged();
      return;
    }
    if (!preparationContext()) player_.load(QStringLiteral("manual-preview"), preview_path_, 0);
    emit stateChanged();
    return;
  }
  if (phase == QLatin1String("done")) {
    busy_ = false;
    job_phase_ = phase;
    progress_ = 1.0;
    exported_count_ = payload.value(QStringLiteral("exported")).toStringList().size();
    failures_ = payload.value(QStringLiteral("failures")).toStringList();
    preview_ready_ = false;
    preview_path_.clear();
    loudness_status_.clear();
    emit stateChanged();
    reload();
    return;
  }
  if (phase == QLatin1String("failed") || phase == QLatin1String("cancelled")) {
    busy_ = false;
    job_phase_ = phase;
    if (phase == QLatin1String("failed")) {
      setError(text_of(payload, "error_code"), payload);
    }
    emit stateChanged();
  }
}

}  // namespace vocalis::app
