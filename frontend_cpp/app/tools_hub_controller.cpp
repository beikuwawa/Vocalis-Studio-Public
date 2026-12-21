#include "app/tools_hub_controller.h"

#include <QFileInfo>
#include <QDir>
#include <QJsonDocument>

#include "app/i18n_catalog.h"

namespace vocalis::app {
namespace {

QString text_of(const QVariantMap& map, const char* key) {
  return map.value(QLatin1String(key)).toString();
}

bool bool_of(const QVariantMap& map, const char* key) {
  return map.value(QLatin1String(key)).toBool();
}

int int_of(const QVariantMap& map, const char* key) {
  return map.value(QLatin1String(key)).toInt();
}

}  // namespace

// ---------------- 控制器 ----------------
ToolsHubController::ToolsHubController(ServiceClient* client, I18nCatalog* i18n,
                                       QObject* parent)
    : QObject(parent), client_(client), i18n_(i18n) {
  if (client_) {
    connect(client_, &ServiceClient::toolsEvent, this,
            [this](const QString& op, const QVariantMap& payload) {
              if (op == QLatin1String("tools.migration.state")) applyMigrationState(payload);
              else if (op == QLatin1String("tools.patch.state")) emit patchState(payload);
            });
  }
  if (i18n_) {
    // 投影里的文案由目录出字：切语言只需重发一次 stateChanged，不重取数据。
    connect(i18n_, &I18nCatalog::languageChanged, this, [this] { emit stateChanged(); });
  }
}

void ToolsHubController::patchRequest(const QString& operation, const QVariantMap& payload) {
  client_->toolsRequest(QStringLiteral("tools.patch.") + operation, payload,
    [this, operation](bool ok, const QVariantMap& result, const QString& code, const QVariantMap& params) {
      if (!ok) {
        emit patchState({{"phase", "failed"}, {"operation", operation},
                         {"detail", params.value("detail", code)}});
      } else if (operation == QLatin1String("attach")) {
        emit patchState({{"phase", "done"}, {"operation", operation}, {"result", result}});
      }
    });
}

int ToolsHubController::toolIndexForId(const QString& id) {
  const QString key = id.trimmed().toLower();
  if (key == QLatin1String("clip")) return ToolClip;
  if (key == QLatin1String("audio")) return ToolAudio;
  if (key == QLatin1String("export") || key == QLatin1String("manual")) return ToolManual;
  if (key == QLatin1String("packages")) return ToolPackages;
  if (key == QLatin1String("installer") || key == QLatin1String("components")) {
    return ToolInstaller;
  }
  if (key == QLatin1String("migrate") || key == QLatin1String("migration")) return ToolMigrate;
  return -1;
}

void ToolsHubController::setToolIndex(int index) {
  // UI selection only: project slot workbenches and their failure remedies use
  // dedicated controllers and remain available. Preserve historical enum values.
  if (index == ToolAudio || index == ToolManual) return;
  if (index < 0 || index >= ToolCount || index == tool_index_) return;
  tool_index_ = index;
  emit stateChanged();
  emit toolIndexChanged();
}

void ToolsHubController::selectTool(int index) { setToolIndex(index); }

void ToolsHubController::selectToolId(const QString& id) {
  const int index = toolIndexForId(id);
  if (index < 0 || index == ToolAudio || index == ToolManual) return;
  setToolIndex(index);
  loadTool(tool_index_);
}

void ToolsHubController::loadTool(int index) {
  switch (index) {
    case ToolMigrate:
      requestMigrationState();
      break;
    default:
      break;  // 音频/安装器的数据源分别由 Shell.audio / Shell.components 负责
  }
}

QString ToolsHubController::sizeLabel(qint64 bytes) const {
  const double value = double(bytes);
  if (bytes >= qint64(1024) * 1024 * 1024) {
    return QStringLiteral("%1 GB").arg(value / (1024.0 * 1024.0 * 1024.0), 0, 'f', 2);
  }
  if (bytes >= 1024 * 1024) {
    return QStringLiteral("%1 MB").arg(value / (1024.0 * 1024.0), 0, 'f', 1);
  }
  return QStringLiteral("%1 KB").arg(value / 1024.0, 0, 'f', 1);
}

QString ToolsHubController::errorLabel(const QString& code, const QString& detail) const {
  if (code.isEmpty()) return QString();
  return i18n_ ? i18n_->message(code, {{QStringLiteral("detail"), detail}}) : code;
}

// ---------------- 迁移向导 ----------------
void ToolsHubController::requestMigrationState() {
  if (!client_) return;
  client_->toolsRequest(QStringLiteral("tools.migration.state"), {},
                        [this](bool ok, const QVariantMap& payload, const QString&,
                               const QVariantMap&) {
                          if (ok && !payload.isEmpty()) applyMigrationState(payload);
                        });
}

void ToolsHubController::migrationChooseSource(const QUrl& url) {
  const QString path = url.isLocalFile() ? url.toLocalFile() : QString();
  if (path.isEmpty() || migrationRunning()) return;
  migrationOpenProject(path);
}

void ToolsHubController::migrationOpenProject(const QString& source, const QString& recoveryRecord) {
  if (migrationRunning()) return;
  const QString path = source.trimmed().isEmpty() ? QString() : QDir::cleanPath(QDir::fromNativeSeparators(source));
  if (path != QDir::cleanPath(QDir::fromNativeSeparators(migration_source_))) {
    migrationReset();
    migration_source_ = path;
    migration_requested_destination_.clear();
    migration_record_path_ = recoveryRecord;
  } else if (!recoveryRecord.isEmpty()) migration_record_path_ = recoveryRecord;
  emit stateChanged();
}

void ToolsHubController::migrationChooseDestination(const QUrl& url) {
  if (!url.isLocalFile() || migrationRunning()) return;
  setMigrationRequestedDestination(QDir(url.toLocalFile()).filePath(
      QFileInfo(migration_source_).fileName() + QStringLiteral("_规范化")));
}

void ToolsHubController::setMigrationRequestedDestination(const QString& path) {
  if (migrationRunning() || migration_requested_destination_ == path) return;
  migration_requested_destination_ = path;
  migrationReset();
}

void ToolsHubController::migrationChooseRecord(const QUrl& url) {
  if (!url.isLocalFile() || migrationRunning()) return;
  migration_record_path_ = url.toLocalFile();
  emit stateChanged();
}

void ToolsHubController::migrationPlan(const QString& mode) {
  if (!client_ || migrationRunning()) return;
  if (migration_source_.isEmpty()) {
    setMigrationFailure(QStringLiteral("migration_source_missing"), {});
    return;
  }
  QVariantMap payload{{QStringLiteral("source"), migration_source_}};
  payload.insert(QStringLiteral("mode"), mode);
  if (mode != QLatin1String("compact") && !migration_requested_destination_.trimmed().isEmpty())
    payload.insert(QStringLiteral("destination"), migration_requested_destination_.trimmed());
  migration_mode_ = mode;
  clearMigrationDetails();
  prepareMigration(QStringLiteral("plan"), payload);
}

void ToolsHubController::prepareMigration(const QString& operation, const QVariantMap& payload) {
  if (!client_ || migrationRunning()) return;
  migration_pending_op_ = operation;
  migration_pending_payload_ = payload;
  migration_phase_ = QStringLiteral("preparing");
  migration_error_code_.clear();
  migration_error_detail_.clear();
  migration_confirmation_.clear();
  migration_progress_ = 0.0;
  emit stateChanged();
  emit migrationPreparationRequested(payload.value(QStringLiteral("source")).toString());
}

void ToolsHubController::continueMigrationAfterPreparation() {
  if (migration_phase_ != QLatin1String("preparing") || migration_pending_op_.isEmpty()) return;
  const QString operation = migration_pending_op_;
  const QVariantMap payload = migration_pending_payload_;
  migration_pending_op_.clear(); migration_pending_payload_.clear();
  sendMigration(operation, payload);
}

void ToolsHubController::migrationPreparationFailed(const QString& detail) {
  migration_pending_op_.clear(); migration_pending_payload_.clear();
  setMigrationFailure(QStringLiteral("migration_failed"), {{QStringLiteral("detail"), detail}});
}

void ToolsHubController::migrationPreparationCancelFinished() {
  if (migration_phase_ != QLatin1String("cancelling") || !migration_pending_op_.isEmpty()) return;
  migration_phase_ = QStringLiteral("cancelled"); emit stateChanged();
}

void ToolsHubController::sendMigration(const QString& operation, const QVariantMap& payload) {
  if (!client_) return;
  migration_phase_ = operation == QLatin1String("plan") ? QStringLiteral("planning")
      : operation == QLatin1String("execute") ? QStringLiteral("executing") : QStringLiteral("recovering");
  migration_follow_result_ = true;
  emit stateChanged();
  client_->toolsRequest(QStringLiteral("tools.migration.") + operation, payload,
                        [this](bool ok, const QVariantMap&, const QString& code,
                               const QVariantMap& params) {
                          if (ok) return;  // 后续进度/结果全走事件
                          setMigrationFailure(code, params);
                        });
}

void ToolsHubController::migrationExecute() {
  if (!client_ || migrationRunning() || !migrationCanExecute()) return;
  migration_confirmation_ = migration_phase_ == QLatin1String("rollback_review")
      ? QStringLiteral("rollback.apply") : QStringLiteral("execute");
  emit stateChanged();
  emit migrationConfirmationRequested();
}

void ToolsHubController::migrationConfirm(bool confirmed) {
  const QString operation = migration_confirmation_;
  migration_confirmation_.clear(); emit stateChanged();
  if (!confirmed || operation.isEmpty() || migrationRunning() || !migrationCanExecute()) return;
  QVariantMap payload{{QStringLiteral("confirmed"), true}};
  if (operation == QLatin1String("execute")) payload.insert(QStringLiteral("expected_plan_sha256"), migration_plan_sha_);
  else payload.insert(QStringLiteral("expected_migration_id"), migration_id_);
  sendMigration(operation, payload);
}

void ToolsHubController::migrationResume() {
  if (migrationRunning()) return;
  if (migration_record_path_.isEmpty()) { setMigrationFailure(QStringLiteral("migration_record_missing"), {}); return; }
  clearMigrationDetails();
  prepareMigration(QStringLiteral("resume"), {{QStringLiteral("source"), migration_source_},
      {QStringLiteral("record_path"), migration_record_path_}});
}

void ToolsHubController::migrationRecover() {
  if (migrationRunning()) return;
  if (migration_record_path_.isEmpty()) { setMigrationFailure(QStringLiteral("migration_record_missing"), {}); return; }
  prepareMigration(QStringLiteral("recover"), {{QStringLiteral("source"), migration_source_},
      {QStringLiteral("record_path"), migration_record_path_}});
}

void ToolsHubController::migrationRollbackReview() {
  if (migrationRunning()) return;
  if (migration_record_path_.isEmpty()) { setMigrationFailure(QStringLiteral("migration_record_missing"), {}); return; }
  clearMigrationDetails();
  prepareMigration(QStringLiteral("rollback.review"), {{QStringLiteral("source"),
      migration_destination_.isEmpty() ? migration_source_ : migration_destination_},
      {QStringLiteral("record_path"), migration_record_path_}});
}

void ToolsHubController::migrationCancel() {
  if (!client_ || !migrationRunning()) return;
  if (migration_phase_ == QLatin1String("preparing")) {
    migration_pending_op_.clear(); migration_pending_payload_.clear();
    migration_phase_ = QStringLiteral("cancelling");
    emit migrationPreparationCancelled(); emit stateChanged(); return;
  }
  if (migration_phase_ == QLatin1String("cancelling")) return;
  migration_phase_ = QStringLiteral("cancelling"); emit stateChanged();
  client_->toolsRequest(QStringLiteral("tools.migration.cancel"), {},
                        [](bool, const QVariantMap&, const QString&, const QVariantMap&) {});
}

void ToolsHubController::migrationReset() {
  if (migrationRunning()) return;
  ++migration_generation_;
  migration_phase_ = QStringLiteral("idle");
  migration_destination_.clear();
  migration_stage_.clear();
  migration_progress_ = 0.0;
  migration_error_code_.clear();
  migration_error_detail_.clear();
  migration_diagnostics_.clear();
  migration_plan_sha_.clear(); migration_id_.clear(); migration_backup_.clear();
  migration_confirmation_.clear(); migration_difference_counts_.clear();
  migration_pending_op_.clear(); migration_pending_payload_.clear();
  migration_follow_result_ = false;
  clearMigrationDetails();
  emit stateChanged();
}

void ToolsHubController::applyMigrationState(const QVariantMap& payload) {
  const QString phase = text_of(payload, "phase");
  if (!phase.isEmpty() && phase != QLatin1String("running")) migration_phase_ = phase;
  const QString stage = text_of(payload, "stage");
  if (!stage.isEmpty()) migration_stage_ = stage;
  if (payload.contains(QStringLiteral("ratio"))) {
    migration_progress_ = payload.value(QStringLiteral("ratio")).toDouble();
  }
  if (payload.contains(QStringLiteral("source"))) {
    const QString source = text_of(payload, "source");
    if (!source.isEmpty() && phase != QLatin1String("rollback_review")) migration_source_ = source;
  }
  if (payload.contains(QStringLiteral("destination"))) {
    migration_destination_ = text_of(payload, "destination");
  }
  if (payload.contains(QStringLiteral("mode"))) migration_mode_ = text_of(payload, "mode");
  if (payload.contains(QStringLiteral("backup"))) migration_backup_ = text_of(payload, "backup");
  if (payload.contains(QStringLiteral("plan_sha256"))) migration_plan_sha_ = text_of(payload, "plan_sha256");
  if (payload.contains(QStringLiteral("migration_id"))) migration_id_ = text_of(payload, "migration_id");
  if (!text_of(payload, "journal").isEmpty()) migration_record_path_ = text_of(payload, "journal");
  if (!text_of(payload, "record_path").isEmpty()) migration_record_path_ = text_of(payload, "record_path");
  if (payload.contains(QStringLiteral("file_count"))) {
    migration_file_count_ = int_of(payload, "file_count");
  }
  if (payload.contains(QStringLiteral("total_bytes"))) {
    migration_total_bytes_ = payload.value(QStringLiteral("total_bytes")).toLongLong();
  }
  if (payload.contains(QStringLiteral("blocking"))) {
    migration_blocking_ = int_of(payload, "blocking");
  }
  if (payload.contains(QStringLiteral("diagnostics"))) {
    QStringList lines;
    const QVariantList rows = payload.value(QStringLiteral("diagnostics")).toList();
    for (const QVariant& raw : rows) {
      const QVariantMap row = raw.toMap();
      const QString path = text_of(row, "path");
      const QString reason = text_of(row, "reason");
      lines.append(QStringLiteral("%1 — %2").arg(
          QFileInfo(path).fileName().isEmpty() ? path : QFileInfo(path).fileName(), reason));
    }
    migration_diagnostics_ = lines;
  }
  if (phase == QLatin1String("planned") || phase == QLatin1String("executing")) {
    migration_error_code_.clear();
    migration_error_detail_.clear();
  }
  if (phase == QLatin1String("failed") || phase == QLatin1String("cancelled")) {
    const QString code = text_of(payload, "error_code");
    migration_error_code_ = code.isEmpty() ? phase : code;
    migration_error_detail_ = text_of(payload, "detail");
  }
  if (phase == QLatin1String("published_index_pending")) {
    migration_error_code_ = text_of(payload, "error_code");
    migration_error_detail_ = text_of(payload, "detail");
  }
  if (phase == QLatin1String("planned") || phase == QLatin1String("rollback_review")) {
    ++migration_generation_; clearMigrationDetails();
    migration_detail_kind_ = phase == QLatin1String("rollback_review") ? QStringLiteral("differences") : QStringLiteral("files");
    migration_difference_counts_ = payload.value(QStringLiteral("difference_counts")).toMap();
    loadMigrationDetails(migration_detail_kind_, 0);
  }
  if (phase == QLatin1String("done") && bool_of(payload, "indexed") && migration_follow_result_) {
    migration_follow_result_ = false;
    const auto project = payload.value(QStringLiteral("project")).toMap();
    if (client_ && !project.isEmpty()) client_->adoptMigratedProject(project);
  }
  if (phase == QLatin1String("failed") || phase == QLatin1String("cancelled")
      || phase == QLatin1String("published_index_pending")) migration_follow_result_ = false;
  emit stateChanged();
}

void ToolsHubController::setMigrationFailure(const QString& code, const QVariantMap& params) {
  migration_follow_result_ = false;
  migration_phase_ = QStringLiteral("failed");
  migration_error_code_ = code;
  migration_error_detail_ = params.value(QStringLiteral("detail")).toString();
  emit stateChanged();
}

QString ToolsHubController::migrationError() const {
  return errorLabel(migration_error_code_, migration_error_detail_);
}

QString ToolsHubController::migrationSummaryText() const {
  if (!i18n_) return QString();
  if (migration_phase_ == QLatin1String("planned")) {
    return i18n_->text(QStringLiteral("tools.migration.summary"),
                       {{QStringLiteral("files"), migration_file_count_},
                        {QStringLiteral("size"), sizeLabel(migration_total_bytes_)}});
  }
  if (migration_phase_ == QLatin1String("done")) {
    return i18n_->text(QStringLiteral("tools.migration.done"));
  }
  return QString();
}

QString ToolsHubController::migrationStage() const {
  if (!i18n_ || migration_stage_.isEmpty()) return QString();
  const QString key = QStringLiteral("tools.migration.stage.") + migration_stage_;
  const QString text = i18n_->text(key);
  return text == key ? migration_stage_ : text;  // 未登记的阶段直接显示内部码
}

bool ToolsHubController::migrationRunning() const {
  return migration_phase_ == QLatin1String("preparing") || migration_phase_ == QLatin1String("planning")
      || migration_phase_ == QLatin1String("executing") || migration_phase_ == QLatin1String("recovering")
      || migration_phase_ == QLatin1String("cancelling");
}

bool ToolsHubController::migrationCanExecute() const {
  return (migration_phase_ == QLatin1String("planned") && migration_blocking_ == 0 && !migration_plan_sha_.isEmpty())
      || (migration_phase_ == QLatin1String("rollback_review") && !migration_id_.isEmpty());
}

QString ToolsHubController::migrationConfirmationText() const {
  if (!i18n_) return QString();
  if (migration_confirmation_ == QLatin1String("rollback.apply"))
    return i18n_->text(QStringLiteral("migration.confirm_restore"), {
        {QStringLiteral("added"), migration_difference_counts_.value(QStringLiteral("added"))},
        {QStringLiteral("changed"), migration_difference_counts_.value(QStringLiteral("changed"))},
        {QStringLiteral("missing"), migration_difference_counts_.value(QStringLiteral("missing"))}});
  return i18n_->text(QStringLiteral("migration.confirm_execute"), {
      {QStringLiteral("source"), migration_source_}, {QStringLiteral("destination"), migration_destination_},
      {QStringLiteral("backup"), migration_backup_}});
}

QStringList ToolsHubController::migrationDetailKinds() const {
  return migration_phase_ == QLatin1String("rollback_review") ? QStringList{QStringLiteral("differences")}
      : QStringList{QStringLiteral("files"), QStringLiteral("diagnostics"), QStringLiteral("references"), QStringLiteral("links")};
}
QStringList ToolsHubController::migrationDetailLabels() const {
  QStringList result;
  for (const auto& kind : migrationDetailKinds()) result << (i18n_ ? i18n_->text(QStringLiteral("migration.details.") + kind) : kind);
  return result;
}
int ToolsHubController::migrationDetailIndex() const { return migrationDetailKinds().indexOf(migration_detail_kind_); }
QStringList ToolsHubController::migrationDetailLines() const {
  QStringList result;
  for (const auto& row : migration_detail_rows_)
    result << QString::fromUtf8(QJsonDocument::fromVariant(row).toJson(QJsonDocument::Indented));
  return result;
}
QString ToolsHubController::migrationDetailSummary() const {
  return i18n_ ? i18n_->text(QStringLiteral("migration.details.range"), {
      {QStringLiteral("total"), migration_detail_total_},
      {QStringLiteral("first"), migration_detail_total_ ? migration_detail_offset_ + 1 : 0},
      {QStringLiteral("last"), migration_detail_offset_ + migration_detail_rows_.size()}}) : QString();
}
void ToolsHubController::clearMigrationDetails() {
  migration_detail_pages_.clear(); migration_detail_rows_.clear();
  migration_detail_offset_ = migration_detail_total_ = 0; migration_details_loading_ = false;
}
void ToolsHubController::migrationSelectDetails(int index) {
  const auto kinds = migrationDetailKinds();
  if (index < 0 || index >= kinds.size() || migrationRunning()) return;
  migration_detail_kind_ = kinds.at(index); loadMigrationDetails(migration_detail_kind_, 0);
}
void ToolsHubController::migrationDetailsPage(int direction) {
  if ((direction < 0 && !migrationDetailsPrevious()) || (direction > 0 && !migrationDetailsNext())) return;
  loadMigrationDetails(migration_detail_kind_, migration_detail_offset_ + (direction < 0 ? -120 : 120));
}
void ToolsHubController::loadMigrationDetails(const QString& kind, int offset) {
  if (!client_) return;
  migration_detail_kind_ = kind; migration_detail_offset_ = offset;
  const QString cacheKey = kind + QLatin1Char(':') + QString::number(offset);
  auto apply = [this](const QVariantMap& page) {
    migration_detail_rows_ = page.value(QStringLiteral("items")).toList();
    migration_detail_total_ = page.value(QStringLiteral("total")).toInt();
    migration_details_loading_ = false; emit stateChanged();
  };
  if (migration_detail_pages_.contains(cacheKey)) { apply(migration_detail_pages_.value(cacheKey)); return; }
  migration_details_loading_ = true; emit stateChanged();
  const auto generation = migration_generation_;
  client_->toolsRequest(QStringLiteral("tools.migration.details"), {{QStringLiteral("kind"), kind},
      {QStringLiteral("offset"), offset}, {QStringLiteral("limit"), 120}},
      [this, generation, kind, offset, cacheKey, apply](bool ok, const QVariantMap& page,
          const QString& code, const QVariantMap& params) {
    if (generation != migration_generation_) return;
    if (ok) migration_detail_pages_.insert(cacheKey, page);
    if (kind != migration_detail_kind_ || offset != migration_detail_offset_) return;
    if (ok) apply(page);
    else { migration_details_loading_ = false; migration_error_code_ = code;
      migration_error_detail_ = params.value(QStringLiteral("detail")).toString(); emit stateChanged(); }
  });
}

}  // namespace vocalis::app
