#include "app/tool_packages_controller.h"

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

}  // namespace

ToolPackageModel::ToolPackageModel(QObject* parent) : QAbstractListModel(parent) {}

int ToolPackageModel::rowCount(const QModelIndex& parent) const {
  return parent.isValid() ? 0 : items_.size();
}

QVariant ToolPackageModel::data(const QModelIndex& index, int role) const {
  if (!index.isValid() || index.row() < 0 || index.row() >= items_.size()) return {};
  const Item& item = items_.at(index.row());
  switch (role) {
    case ToolIdRole: return item.tool_id;
    case EnabledRole: return item.enabled;
    case ActiveRole: return item.active_version;
    case AvailableRole: return item.available;
    case VersionsRole: return item.versions.join(QStringLiteral(", "));
    case ReasonRole: return item.reason;
    case VersionNotesRole: return item.version_notes;
    default: return {};
  }
}

QHash<int, QByteArray> ToolPackageModel::roleNames() const {
  return {{ToolIdRole, "toolId"}, {EnabledRole, "enabledLabel"},
          {ActiveRole, "activeVersion"}, {AvailableRole, "available"},
          {VersionsRole, "versionsLabel"}, {ReasonRole, "reasonLabel"},
          {VersionNotesRole, "versionNotes"}};
}

const ToolPackageModel::Item* ToolPackageModel::at(int row) const {
  if (row < 0 || row >= items_.size()) return nullptr;
  return &items_.at(row);
}

void ToolPackageModel::setItems(QVector<Item> items) {
  beginResetModel();
  items_ = std::move(items);
  endResetModel();
  emit countChanged();
}

PackageJournalModel::PackageJournalModel(QObject* parent) : QAbstractListModel(parent) {}

int PackageJournalModel::rowCount(const QModelIndex& parent) const {
  return parent.isValid() ? 0 : items_.size();
}

QVariant PackageJournalModel::data(const QModelIndex& index, int role) const {
  if (!index.isValid() || index.row() < 0 || index.row() >= items_.size()) return {};
  const Item& item = items_.at(index.row());
  switch (role) {
    case TransactionRole: return item.transaction_id;
    case StateRole: return item.state;
    case ErrorRole: return item.error;
    default: return {};
  }
}

QHash<int, QByteArray> PackageJournalModel::roleNames() const {
  return {{TransactionRole, "transactionId"}, {StateRole, "stateLabel"},
          {ErrorRole, "errorLabel"}};
}

QString PackageJournalModel::transactionAt(int row) const {
  if (row < 0 || row >= items_.size()) return QString();
  return items_.at(row).transaction_id;
}

void PackageJournalModel::setItems(QVector<Item> items) {
  beginResetModel();
  items_ = std::move(items);
  endResetModel();
  emit countChanged();
}

ToolPackagesController::ToolPackagesController(ServiceClient* client, I18nCatalog* i18n,
                                               QObject* parent)
    : QObject(parent), client_(client), i18n_(i18n) {
  if (client_) {
    connect(client_, &ServiceClient::toolsEvent, this,
            [this](const QString& op, const QVariantMap& payload) {
              if (op == QLatin1String("tools.packages.state")) applyEvent(payload);
            });
  }
  if (i18n_) {
    connect(i18n_, &I18nCatalog::languageChanged, this, [this] { emit stateChanged(); });
  }
}

QString ToolPackagesController::inspectionPublisherLine() const {
  if (!i18n_) return inspection_publisher_;
  return QStringLiteral("%1 · %2").arg(
      i18n_->text(QStringLiteral("tools.packages.publisher")),
      inspection_publisher_.isEmpty()
          ? i18n_->text(QStringLiteral("tools.packages.publisher_unknown"))
          : inspection_publisher_);
}

QString ToolPackagesController::summary() const {
  if (!loaded_ || !i18n_) return QString();
  return i18n_->text(QStringLiteral("tools.packages.summary"),
                     {{QStringLiteral("tools"), total_},
                      {QStringLiteral("journals"), journals_.count()}});
}

QString ToolPackagesController::jobStage() const {
  if (!i18n_ || job_stage_.isEmpty()) return {};
  QString stage = job_stage_;
  if (stage == QLatin1String("inspect")) stage = QStringLiteral("verifying");
  if (stage == QLatin1String("install") || stage == QLatin1String("recover")
      || stage == QLatin1String("activate") || stage == QLatin1String("uninstall")
      || stage == QLatin1String("set_enabled")) stage = QStringLiteral("starting");
  return i18n_->text(QStringLiteral("tools.packages.phase.") + stage);
}

QString ToolPackagesController::jobProgressText() const {
  if (!i18n_ || progress_details_.isEmpty()) return {};
  QStringList parts;
  if (progress_determinate_) parts << i18n_->text(QStringLiteral("tools.packages.phase_percent"),
      {{QStringLiteral("percent"), qRound(progress_ * 100)}});
  const auto checks = progress_details_.value(QStringLiteral("check_total")).toLongLong();
  if (checks > 0) parts << i18n_->text(QStringLiteral("tools.packages.structure_progress"),
      {{QStringLiteral("current"), progress_details_.value(QStringLiteral("checked_files")).toLongLong()},
       {QStringLiteral("total"), checks}});
  const auto bytes = progress_details_.value(QStringLiteral("total_bytes")).toLongLong();
  if (bytes > 0) parts << i18n_->text(QStringLiteral("tools.packages.byte_progress"),
      {{QStringLiteral("current"), sizeLabel(progress_details_.value(QStringLiteral("current_bytes")).toLongLong())},
       {QStringLiteral("total"), sizeLabel(bytes)}});
  const auto files = progress_details_.value(QStringLiteral("total")).toLongLong();
  if (files > 0) parts << i18n_->text(QStringLiteral("tools.packages.file_progress"),
      {{QStringLiteral("current"), progress_details_.value(QStringLiteral("current")).toLongLong()},
       {QStringLiteral("total"), files}});
  parts << i18n_->text(QStringLiteral("tools.packages.elapsed"),
      {{QStringLiteral("seconds"), QString::number(progress_details_.value(QStringLiteral("elapsed_s")).toDouble(), 'f', 1)}});
  return parts.join(QStringLiteral(" · "));
}

QString ToolPackagesController::inspectionContents() const {
  if (!i18n_ || !inspected_) return {};
  return i18n_->text(QStringLiteral("tools.packages.contents"),
                     {{QStringLiteral("models"), inspection_models_.join(QStringLiteral(" / "))},
                      {QStringLiteral("python"), inspection_python_}});
}

QString ToolPackagesController::inspectionAsr() const {
  if (!i18n_ || !inspected_) return {};
  if (inspection_asr_ == QStringList{QStringLiteral("faster_whisper")})
    return i18n_->text(QStringLiteral("tools.packages.whisper_only"));
  return inspection_asr_.join(QStringLiteral(" / "));
}

QString ToolPackagesController::errorLabel() const {
  if (error_code_.isEmpty()) return QString();
  // 整份 params 交给目录插值（bad_params 要 {field}，迁移类要 {path}/{detail}）。
  return i18n_ ? i18n_->message(error_code_, error_params_) : error_code_;
}

QString ToolPackagesController::selectedTool() const {
  const ToolPackageModel::Item* item = tools_.at(selected_);
  return item ? item->tool_id : QString();
}

QStringList ToolPackagesController::versions() const {
  const ToolPackageModel::Item* item = tools_.at(selected_);
  return item ? item->versions : QStringList();
}

QString ToolPackagesController::selectedVersion() const {
  const QStringList list = versions();
  if (version_index_ < 0 || version_index_ >= list.size()) return QString();
  return list.at(version_index_);
}

bool ToolPackagesController::selectedEnabled() const {
  const ToolPackageModel::Item* item = tools_.at(selected_);
  return item ? item->enabled : false;
}

void ToolPackagesController::setVersionIndex(int index) {
  if (index < 0 || index >= versions().size() || index == version_index_) return;
  version_index_ = index;
  emit stateChanged();
}

QString ToolPackagesController::sizeLabel(qint64 bytes) const {
  if (bytes >= qint64(1024) * 1024 * 1024) {
    return QStringLiteral("%1 GB").arg(double(bytes) / (1024.0 * 1024.0 * 1024.0), 0, 'f', 2);
  }
  if (bytes >= 1024 * 1024) {
    return QStringLiteral("%1 MB").arg(double(bytes) / (1024.0 * 1024.0), 0, 'f', 1);
  }
  return QStringLiteral("%1 KB").arg(double(bytes) / 1024.0, 0, 'f', 1);
}

void ToolPackagesController::setError(const QString& code, const QVariantMap& params) {
  error_code_ = code;
  error_detail_ = params.value(QStringLiteral("detail")).toString();
  error_params_ = params;
  emit stateChanged();
}

void ToolPackagesController::request(const QString& op, const QVariantMap& payload) {
  if (!client_) return;
  client_->toolsRequest(op, payload,
                        [this, op](bool ok, const QVariantMap& result, const QString& code,
                                   const QVariantMap& params) {
                          if (!ok) {
                            setError(code, params);
                            return;
                          }
                          if (result.contains(QStringLiteral("items"))) applyOverview(result);
                          const bool resynced = op == QLatin1String("tools.packages.activate")
                                                || op == QLatin1String("tools.packages.disable");
                          if (resynced) {
                            reload();
                          }
                          if (op == QLatin1String("tools.packages.journals")) {
                            QVector<PackageJournalModel::Item> rows;
                            for (const QVariant& raw :
                                 result.value(QStringLiteral("items")).toList()) {
                              const QVariantMap row = raw.toMap();
                              rows.push_back({text_of(row, "transaction_id"),
                                              text_of(row, "state"),
                                              text_of(row, "error")});
                            }
                            journals_.setItems(std::move(rows));
                          }
                          emit stateChanged();
                        });
}

void ToolPackagesController::reload() {
  request(QStringLiteral("tools.packages.overview"), {});
}

void ToolPackagesController::applyOverview(const QVariantMap& payload) {
  QVector<ToolPackageModel::Item> rows;
  for (const QVariant& raw : payload.value(QStringLiteral("items")).toList()) {
    const QVariantMap row = raw.toMap();
    ToolPackageModel::Item item;
    item.tool_id = text_of(row, "tool_id");
    item.enabled = bool_of(row, "enabled");
    item.active_version = text_of(row, "active");
    item.available = bool_of(row, "available");
    item.versions = row.value(QStringLiteral("installed_versions")).toStringList();
    item.reason = text_of(row, "reason");
    // 每条版本一行 + 四取一的状态（当前·执行前预检 / 已禁用 / 保留版本 /
    // 已卸载·文件保留），与旧对话框的 tree 行一致（tool_packages_dialog.py:153-157）。
    // 文案在 C++ 组装（QML 不做字符串拼接纪律）。
    for (const QVariant& entry : row.value(QStringLiteral("versions")).toList()) {
      const QVariantMap record = entry.toMap();
      const QString version = text_of(record, "version");
      const QString key = text_of(record, "state");
      const QString label = key.isEmpty()
                                ? QString()
                                : i18n_ ? i18n_->text(QStringLiteral("tools.packages.state.") + key)
                                        : QString();
      item.version_notes.append(label.isEmpty()
                                    ? version
                                    : QStringLiteral("%1 · %2").arg(version, label));
    }
    rows.push_back(item);
  }
  tools_.setItems(std::move(rows));
  total_ = int_of(payload, "count");
  root_ = text_of(payload, "root");
  in_use_ = bool_of(payload, "inUse");
  if (selected_ >= tools_.count()) selected_ = -1;

  QVector<PackageJournalModel::Item> journals;
  for (const QVariant& raw : payload.value(QStringLiteral("journals")).toList()) {
    const QVariantMap row = raw.toMap();
    journals.push_back({text_of(row, "transaction_id"), text_of(row, "state"),
                        text_of(row, "error")});
  }
  journals_.setItems(std::move(journals));
  loaded_ = true;
  error_code_.clear();
  error_detail_.clear();
  emit stateChanged();
}

void ToolPackagesController::select(int row) {
  if (row < 0 || row >= tools_.count()) return;
  selected_ = row;
  version_index_ = 0;
  // 默认停在当前激活版本上（有的话）。
  const ToolPackageModel::Item* item = tools_.at(row);
  if (item) {
    const int active = item->versions.indexOf(item->active_version);
    if (active >= 0) version_index_ = active;
  }
  emit stateChanged();
}

void ToolPackagesController::inspect(const QUrl& archive) {
  const QString path = archive.isLocalFile() ? archive.toLocalFile() : QString();
  if (path.isEmpty()) return;
  // 重新检查前先释放上一份凭据：服务侧凭据表有上限，靠淘汰会留下过期句柄。
  if (!inspection_id_.isEmpty()) closeInspection();
  inspected_ = false;
  inspection_id_.clear();
  inspection_publisher_.clear();
  job_phase_ = QStringLiteral("inspecting");
  progress_ = 0.0;
  emit stateChanged();
  request(QStringLiteral("tools.packages.inspect"),
          {{QStringLiteral("path"), path}});
}

void ToolPackagesController::closeInspection() {
  if (inspection_id_.isEmpty() || !client_) return;
  const QString id = inspection_id_;
  inspection_id_.clear();
  inspected_ = false;
  inspection_publisher_.clear();
  client_->toolsRequest(QStringLiteral("tools.packages.close_inspection"),
                        {{QStringLiteral("inspection_id"), id}},
                        [](bool, const QVariantMap&, const QString&, const QVariantMap&) {});
  emit stateChanged();
}

bool ToolPackagesController::isZipFile(const QUrl& url) const {
  const QString path = url.isLocalFile() ? url.toLocalFile() : url.toString();
  return path.endsWith(QLatin1String(".zip"), Qt::CaseInsensitive);
}

void ToolPackagesController::install(bool force) {
  if (inspection_id_.isEmpty() || in_use_) return;
  job_phase_ = QStringLiteral("running");
  if (force) conflict_detected_ = false;
  emit stateChanged();
  request(QStringLiteral("tools.packages.install"),
          {{QStringLiteral("inspection_id"), inspection_id_},
           {QStringLiteral("force"), force}});
}

void ToolPackagesController::activate() {
  if (selected_ < 0 || in_use_) return;
  request(QStringLiteral("tools.packages.activate"),
          {{QStringLiteral("tool_id"), selectedTool()},
           {QStringLiteral("package_id"), selectedVersion()}});
}

void ToolPackagesController::uninstall() {
  if (selected_ < 0 || in_use_) return;
  request(QStringLiteral("tools.packages.uninstall"),
          {{QStringLiteral("tool_id"), selectedTool()},
           {QStringLiteral("package_id"), selectedVersion()}});
}

void ToolPackagesController::setSelectedEnabled(bool enabled) {
  if (selected_ < 0 || in_use_) return;
  request(QStringLiteral("tools.packages.disable"),
          {{QStringLiteral("tool_id"), selectedTool()},
           {QStringLiteral("enabled"), enabled}});
}

void ToolPackagesController::recover(const QString& transactionId) {
  if (transactionId.isEmpty() || in_use_) return;
  request(QStringLiteral("tools.packages.recover"),
          {{QStringLiteral("transaction_id"), transactionId}});
}

void ToolPackagesController::cancel() {
  if (!client_) return;
  client_->toolsRequest(QStringLiteral("tools.packages.cancel"), {},
                        [](bool, const QVariantMap&, const QString&, const QVariantMap&) {});
}

void ToolPackagesController::applyEvent(const QVariantMap& payload) {
  const QString phase = text_of(payload, "phase");
  const QString operation = text_of(payload, "operation");
  if (phase == QLatin1String("starting") || phase == QLatin1String("running")) {
    busy_ = true;
    if (phase == QLatin1String("starting")) { progress_ = 0.0; progress_details_.clear(); }
    progress_determinate_ = payload.value(QStringLiteral("determinate"), false).toBool();
    if (payload.contains(QStringLiteral("elapsed_s"))) progress_details_ = payload;
    job_phase_ = phase == QLatin1String("starting") ? QStringLiteral("starting")
                                                   : QStringLiteral("running");
    if (payload.contains(QStringLiteral("ratio"))) {
      progress_ = payload.value(QStringLiteral("ratio")).toDouble();
    }
    job_stage_ = text_of(payload, "stage");
    if (job_stage_.isEmpty()) job_stage_ = operation;
    emit stateChanged();
    return;
  }
  busy_ = false;
  if (phase == QLatin1String("done")) {
    job_phase_ = QStringLiteral("done");
    job_stage_ = QStringLiteral("complete");
    progress_determinate_ = true;
    progress_ = 1.0;
    // 安装成功即视为冲突已解决（强制覆盖后不能还挂着红条）。
    if (operation == QLatin1String("install")) {
      conflict_detected_ = false;
      conflict_versions_.clear();
    }
    const QVariantMap result = payload.value(QStringLiteral("result")).toMap();
    if (operation == QLatin1String("inspect")) {
      inspection_id_ = text_of(result, "inspection_id");
      const QVariantMap view = result.value(QStringLiteral("projection")).toMap();
      inspected_ = true;
      inspection_tool_ = text_of(view, "tool_id");
      inspection_version_ = text_of(view, "version");
      inspection_platform_ = text_of(view, "platform");
      inspection_size_ = sizeLabel(view.value(QStringLiteral("total_bytes")).toLongLong());
      installable_ = bool_of(view, "installable");
      inspection_reason_ = text_of(view, "reason");
      inspection_publisher_ = text_of(view, "publisher");
      inspection_models_ = view.value(QStringLiteral("model_versions")).toStringList();
      inspection_python_ = text_of(view, "python_version");
      inspection_asr_ = view.value(QStringLiteral("asr_engines")).toStringList();
    }
    emit stateChanged();
    if (operation != QLatin1String("inspect")) reload();
    return;
  }
  if (phase == QLatin1String("failed") || phase == QLatin1String("cancelled")) {
    job_phase_ = phase;
    job_stage_ = phase;
    if (phase == QLatin1String("failed")) {
      const QString code = text_of(payload, "error_code");
      // tools_job 的失败事件把 ProjectOpsError.params 包在 params 里（顶层只有 detail）。
      QVariantMap params = payload.value(QStringLiteral("params")).toMap();
      if (!params.contains(QStringLiteral("detail"))) {
        params.insert(QStringLiteral("detail"), text_of(payload, "detail"));
      }
      // 同版本冲突不是普通失败：单独置位，界面据此给「强制覆盖」。
      if (code == QLatin1String("tools_packages_conflict")) {
        conflict_detected_ = true;
        conflict_versions_ = params.value(QStringLiteral("versions")).toStringList();
      }
      setError(code, params);
    }
    emit stateChanged();
  }
}

}  // namespace vocalis::app
