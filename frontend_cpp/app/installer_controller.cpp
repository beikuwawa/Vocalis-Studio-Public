#include "app/installer_controller.h"

#include <QFile>

#include "app/diagnostic.h"
#include "app/i18n_catalog.h"

namespace vocalis::app {
namespace {

QString text_of(const QVariantMap& map, const char* key) {
  return map.value(QLatin1String(key)).toString();
}

bool bool_of(const QVariantMap& map, const char* key) {
  return map.value(QLatin1String(key)).toBool();
}

}  // namespace

InstallerComponentModel::InstallerComponentModel(QObject* parent) : QAbstractListModel(parent) {}

int InstallerComponentModel::rowCount(const QModelIndex& parent) const {
  return parent.isValid() ? 0 : items_.size();
}

QVariant InstallerComponentModel::data(const QModelIndex& index, int role) const {
  if (!index.isValid() || index.row() < 0 || index.row() >= items_.size()) return {};
  const Item& item = items_.at(index.row());
  switch (role) {
    case NameRole: return item.name;
    case BytesRole: return item.bytes;
    case RequestedRole: return item.requested;
    case ReceiptRole: return item.receipt;
    default: return {};
  }
}

QHash<int, QByteArray> InstallerComponentModel::roleNames() const {
  return {{NameRole, "nameLabel"}, {BytesRole, "bytesLabel"},
          {RequestedRole, "requested"}, {ReceiptRole, "hasReceipt"}};
}

const InstallerComponentModel::Item* InstallerComponentModel::at(int row) const {
  if (row < 0 || row >= items_.size()) return nullptr;
  return &items_.at(row);
}

int InstallerComponentModel::indexOf(const QString& name) const {
  for (int row = 0; row < items_.size(); ++row) {
    if (items_.at(row).name == name) return row;
  }
  return -1;
}

void InstallerComponentModel::setItems(QVector<Item> items) {
  beginResetModel();
  items_ = std::move(items);
  endResetModel();
  emit countChanged();
}

void InstallerComponentModel::setRequested(int row, bool requested) {
  if (row < 0 || row >= items_.size()) return;
  if (items_[row].requested == requested) return;
  items_[row].requested = requested;
  const QModelIndex index = this->index(row);
  emit dataChanged(index, index, {RequestedRole});
  emit requestedChanged();
}

InstallerController::InstallerController(ServiceClient* client, I18nCatalog* i18n,
                                         QObject* parent)
    : QObject(parent), client_(client), i18n_(i18n) {
  if (client_) {
    connect(client_, &ServiceClient::toolsEvent, this,
            [this](const QString& op, const QVariantMap& payload) {
              if (op == QLatin1String("tools.installer.state")) applyEvent(payload);
              if (op == QLatin1String("components.gsv.changed")) {
                local_gsv_ = payload;
                emit localGsvChanged();
              }
              if (op == QLatin1String("components.asr.models.changed")) {
                if (payload.contains(QStringLiteral("models"))) {
                  ++asr_models_revision_;
                  asr_models_ = payload;
                  if (text_of(payload, "phase") == QLatin1String("done")) asr_models_error_.clear();
                }
                if (text_of(payload, "phase") == QLatin1String("failed")) {
                  asr_models_error_ = text_of(payload, "detail");
                }
                emit asrModelsChanged();
              }
            });
  }
  if (i18n_) {
    connect(i18n_, &I18nCatalog::languageChanged, this, [this] { emit stateChanged(); });
  }
}

QString InstallerController::errorLabel() const {
  if (error_code_.isEmpty()) return QString();
  if (operation_ == QLatin1String("speaker_similarity") && !error_detail_.isEmpty())
    return error_detail_;
  // 整份 params 交给目录插值（bad_params 要 {field}，迁移类要 {path}/{detail}）。
  return i18n_ ? i18n_->message(error_code_, error_params_) : error_code_;
}

bool InstallerController::localGsvBusy() const {
  const QString phase = text_of(local_gsv_.value(QStringLiteral("detection")).toMap(), "phase");
  return local_gsv_request_pending_ || phase == QLatin1String("starting") ||
      phase == QLatin1String("running") || phase == QLatin1String("waiting_tasks") ||
      phase == QLatin1String("releasing");
}

void InstallerController::requestLocalGsv(const QString& op, const QVariantMap& payload) {
  if (!client_ || local_gsv_request_pending_) return;
  local_gsv_request_pending_ = true;
  local_gsv_error_.clear();
  emit localGsvChanged();
  client_->toolsRequest(op, payload,
      [this](bool ok, const QVariantMap& result, const QString& code, const QVariantMap& params) {
        local_gsv_request_pending_ = false;
        if (ok) {
          if (result.contains(QStringLiteral("families"))) local_gsv_ = result;
        } else {
          local_gsv_error_ = text_of(params, "detail");
          if (local_gsv_error_.isEmpty())
            local_gsv_error_ = i18n_ ? i18n_->message(code, params) : code;
        }
        emit localGsvChanged();
      });
}

void InstallerController::refreshLocalGsv() {
  requestLocalGsv(QStringLiteral("components.gsv.state"), {});
}

void InstallerController::saveLocalGsvCandidate(const QString& family, const QString& root,
                                                 const QString& python, const QString& resources) {
  if (localGsvBusy()) return;
  requestLocalGsv(QStringLiteral("components.gsv.candidate"),
      {{QStringLiteral("family"), family}, {QStringLiteral("root"), root.trimmed()},
       {QStringLiteral("python"), python.trimmed()}, {QStringLiteral("resources"), resources.trimmed()}});
}

void InstallerController::detectLocalGsv(const QString& family) {
  if (!localGsvBusy()) requestLocalGsv(QStringLiteral("components.gsv.detect"), {{QStringLiteral("family"), family}});
}

void InstallerController::cancelLocalGsv() {
  if (localGsvBusy()) requestLocalGsv(QStringLiteral("components.gsv.cancel"), {});
}

bool InstallerController::asrModelsBusy() const {
  const QString phase = text_of(asr_models_.value(QStringLiteral("download")).toMap(), "phase");
  return asr_models_request_pending_ || phase == QLatin1String("starting")
      || phase == QLatin1String("progress") || phase == QLatin1String("running");
}

void InstallerController::requestAsrModels(const QString& action, const QVariantMap& payload) {
  if (!client_ || asr_models_request_pending_) return;
  if (action != QLatin1String("cancel") && asrModelsBusy()) return;
  const bool plan = action == QLatin1String("download_plan");
  const bool selecting = action == QLatin1String("select");
  if (selecting)
    diagnostic(QStringLiteral("components.asr.models.select"), QStringLiteral("切换默认识别模型")
               + diagnosticAsrRoute(text_of(payload, "model_id"), text_of(payload, "device")));
  const quint64 revision = asr_models_revision_;
  asr_models_request_pending_ = true;
  asr_models_error_.clear();
  if (action == QLatin1String("download")) asr_download_plan_.clear();
  emit asrModelsChanged();
  client_->flowRequest(QStringLiteral("components.asr.models.") + action, payload,
      [this, plan, revision, selecting](bool ok, const QVariantMap& result, const QString& code, const QVariantMap& params) {
        asr_models_request_pending_ = false;
        if (selecting)
          diagnostic(QStringLiteral("components.asr.models.select"),
                     ok ? QStringLiteral("默认模型选择已保存") : QStringLiteral("默认模型选择失败"));
        if (!ok) {
          asr_models_error_ = text_of(params, "detail");
          if (asr_models_error_.isEmpty()) asr_models_error_ = i18n_ ? i18n_->message(code, params) : code;
        } else if (plan) {
          asr_download_plan_ = result;
        } else if (revision == asr_models_revision_ && result.contains(QStringLiteral("models"))) {
          asr_models_ = result;
        }
        emit asrModelsChanged();
      });
}

int InstallerController::requestAsrCapabilities(const QString& modelId, int gpuIndex) {
  if (!client_ || modelId.isEmpty()) return 0;
  const int id = ++asr_capability_sequence_;
  client_->flowRequest(QStringLiteral("components.asr.models.capabilities"),
      {{QStringLiteral("model_id"), modelId}, {QStringLiteral("gpu_index"), gpuIndex}},
      [this, id, modelId](bool ok, const QVariantMap& result, const QString& code, const QVariantMap& params) {
        const QString device = text_of(result, "auto_device");
        diagnostic(QStringLiteral("components.asr.models.capabilities"),
                   (!ok ? QStringLiteral("能力查询失败") : device.isEmpty() ? QStringLiteral("无可用设备")
                                                                        : QStringLiteral("能力已就绪，自动模式"))
                   + diagnosticAsrRoute(modelId, device));
        const QString error = params.value(QStringLiteral("detail"),
            i18n_ ? i18n_->message(code, params) : code).toString();
        QMetaObject::invokeMethod(this, [this, id, result, ok, error] {
          emit asrCapabilitiesReady(id, result, ok ? QString() : error);
        }, Qt::QueuedConnection);
      });
  return id;
}

void InstallerController::clearAsrDownloadPlan() {
  asr_download_plan_.clear();
  emit asrModelsChanged();
}

QString InstallerController::sizeLabel(qint64 bytes) const {
  if (bytes <= 0) return QString();
  if (bytes >= qint64(1024) * 1024 * 1024) {
    return QStringLiteral("%1 GB").arg(double(bytes) / (1024.0 * 1024.0 * 1024.0), 0, 'f', 2);
  }
  return QStringLiteral("%1 MB").arg(double(bytes) / (1024.0 * 1024.0), 0, 'f', 1);
}

void InstallerController::setError(const QString& code, const QVariantMap& params) {
  error_code_ = code;
  error_detail_ = params.value(QStringLiteral("detail")).toString();
  error_params_ = params;
  emit stateChanged();
}

void InstallerController::request(const QString& op, const QVariantMap& payload) {
  if (!client_) return;
  client_->toolsRequest(op, payload,
                        [this, op, payload](bool ok, const QVariantMap& result, const QString& code,
                                   const QVariantMap& params) {
                          if (!ok) {
                            if (op == QLatin1String("tools.installer.asr_runtime.install")) {
                              const QString target = payload.value(QStringLiteral("engine"), QStringLiteral("runtime")).toString();
                              const QString detail = text_of(params, "detail");
                              applyEvent({{QStringLiteral("operation"), QStringLiteral("asr_runtime")},
                                          {QStringLiteral("install_target"), target},
                                          {QStringLiteral("phase"), QStringLiteral("failed")},
                                          {QStringLiteral("detail"), detail.isEmpty() && i18n_ ? i18n_->message(code, params) : detail}});
                              return;
                            }
                            if (op == QLatin1String("tools.installer.speaker_similarity.install")) {
                              busy_ = false;
                              phase_ = QStringLiteral("failed");
                            }
                            setError(code, params);
                            return;
                          }
                          if (result.contains(QStringLiteral("order"))) applyComponents(result);
                          if (op == QLatin1String("tools.installer.resolve")) {
                            total_bytes_ = sizeLabel(result.value(QStringLiteral("total_bytes")).toLongLong());
                            added_notes_.clear();
                            const QVariantMap added = result.value(QStringLiteral("added")).toMap();
                            for (auto it = added.begin(); it != added.end(); ++it) {
                              added_notes_.append(it.key());
                            }
                            // 勾选状态以服务端算出的闭包为准：取消一个仍被依赖的组件会被
                            // 自动勾回来（等价旧安装器的「被依赖保留 / 最后一个不能取消」）。
                            applySelection(result.value(QStringLiteral("selected")).toStringList());
                          }
                          if (op == QLatin1String("tools.installer.pac")) {
                            pac_ = result.value(QStringLiteral("pac")).toBool();
                          }
                          if (op == QLatin1String("tools.installer.speaker_similarity")) {
                            speaker_similarity_ = result;
                            speaker_similarity_.insert(QStringLiteral("download_size"),
                                sizeLabel(result.value(QStringLiteral("download_bytes")).toLongLong()));
                            speaker_similarity_.insert(QStringLiteral("installed_size"),
                                sizeLabel(result.value(QStringLiteral("installed_bytes")).toLongLong()));
                          }
                          if (op == QLatin1String("tools.installer.asr_runtime")) {
                            asr_runtime_ = result;
                            asr_runtime_.insert(QStringLiteral("installed_size"),
                                sizeLabel(result.value(QStringLiteral("installed_bytes")).toLongLong()));
                          }
                          if (op == QLatin1String("tools.installer.discover")) {
                            // 毫秒级标记检查：先把缺失项立刻上屏，再等 plan() 的详细行。
                            env_lines_.clear();
                            const QVariantList rows = result.value(QStringLiteral("rows")).toList();
                            for (const QVariant& raw : rows) {
                              const QVariantMap row = raw.toMap();
                              if (row.value(QStringLiteral("present")).toBool()) continue;
                              env_lines_.append(
                                  i18n_ ? i18n_->text(QStringLiteral("tools.installer.marker_missing"),
                                                      {{QStringLiteral("label"),
                                                        row.value(QStringLiteral("label")).toString()}})
                                        : row.value(QStringLiteral("label")).toString());
                            }
                            if (result.value(QStringLiteral("missing")).toInt() == 0) {
                              env_lines_.append(
                                  i18n_ ? i18n_->text(QStringLiteral("tools.installer.discover_ok"),
                                                      {{QStringLiteral("n"), rows.size()}})
                                        : QStringLiteral("quick check ok"));
                            }
                          }
                          if (op == QLatin1String("tools.installer.report.rank")) {
                            source_needs_confirm_ = false;
                            if (!result.value(QStringLiteral("found")).toBool()) {
                              source_sets_.clear();
                              source_status_ = i18n_
                                  ? i18n_->text(QStringLiteral("tools.installer.sources_none"), {})
                                  : QStringLiteral("no probe report");
                            } else {
                              source_sets_ = result.value(QStringLiteral("sets")).toList();
                              source_report_path_ = result.value(QStringLiteral("path")).toString();
                              source_status_ = i18n_
                                  ? i18n_->text(QStringLiteral("tools.installer.sources_ranked"),
                                                {{QStringLiteral("sets"), source_sets_.size()}})
                                  : QStringLiteral("ranked");
                            }
                          }
                          if (op == QLatin1String("tools.installer.report.write")) {
                            source_report_path_ = result.value(QStringLiteral("path")).toString();
                            source_needs_confirm_ = result.value(QStringLiteral("needs_confirm")).toBool();
                            if (result.value(QStringLiteral("ok")).toBool()) {
                              source_status_ = i18n_
                                  ? i18n_->text(QStringLiteral("tools.installer.sources_written"),
                                                {{QStringLiteral("sets"),
                                                  result.value(QStringLiteral("sets_count")).toInt()}})
                                  : QStringLiteral("written");
                            } else if (source_needs_confirm_) {
                              source_status_ = i18n_
                                  ? i18n_->text(QStringLiteral("tools.installer.sources_confirm"),
                                                {{QStringLiteral("path"), source_report_path_}})
                                  : QStringLiteral("confirm write");
                            }
                          }
                          if (op == QLatin1String("tools.installer.report.latest")) {
                            if (!result.value(QStringLiteral("found")).toBool()) {
                              source_status_ = i18n_
                                  ? i18n_->text(QStringLiteral("tools.installer.sources_none"), {})
                                  : QStringLiteral("no probe report");
                            }
                          }
                          emit stateChanged();
                        });
}

void InstallerController::reload() {
  request(QStringLiteral("tools.installer.components"), {});
  request(QStringLiteral("tools.installer.pac"), {});
}

void InstallerController::applyComponents(const QVariantMap& payload) {
  const QVariantMap bytes = payload.value(QStringLiteral("bytes")).toMap();
  const QStringList receiptless = payload.value(QStringLiteral("no_receipt")).toStringList();
  QVector<InstallerComponentModel::Item> rows;
  for (const QVariant& raw : payload.value(QStringLiteral("order")).toList()) {
    InstallerComponentModel::Item item;
    item.name = raw.toString();
    item.bytes_value = bytes.value(item.name).toLongLong();
    item.bytes = sizeLabel(item.bytes_value);
    item.requested = true;
    item.receipt = !receiptless.contains(item.name);
    rows.push_back(item);
  }
  components_.setItems(std::move(rows));
  presets_ = payload.value(QStringLiteral("presets")).toMap();
  // 渠道集合由服务回报；缺失时保持空，让面板显示「未读取」而不是假装一套默认值。
  channels_ = payload.value(QStringLiteral("channels")).toStringList();
  // 环境声明 radio：可选值、文案、声明→通道映射全部来自后端共享契约。
  // QVariantList 在 Qt 6.7 没有 toStringList()，逐项转（交接已知坑）。
  declarations_.clear();
  for (const QVariant& raw : payload.value(QStringLiteral("declarations")).toList())
    declarations_.append(raw.toString());
  declaration_labels_.clear();
  for (const QVariant& raw : payload.value(QStringLiteral("declaration_labels")).toList())
    declaration_labels_.append(raw.toString());
  declaration_channels_ = payload.value(QStringLiteral("declaration_channels")).toMap();
  if (!declarations_.isEmpty() && !declarations_.contains(declared_)) {
    declared_ = declarations_.contains(QStringLiteral("both"))
                    ? QStringLiteral("both") : declarations_.first();
  }
  loaded_ = true;
  error_code_.clear();
  error_detail_.clear();
  emit stateChanged();
  resyncSelection();
}

void InstallerController::toggleComponent(int row, bool requested) {
  if (!requested && selectedCount() <= 1) {
    // 旧安装器的「最后一个不能取消」：全不选会让下载/修复没有目标。
    setError(QStringLiteral("tools_installer_keep_one"), {});
    return;
  }
  components_.setRequested(row, requested);
  resyncSelection();
}

void InstallerController::setAll(bool requested) {
  if (!requested) {
    setError(QStringLiteral("tools_installer_keep_one"), {});
    return;
  }
  for (int row = 0; row < components_.count(); ++row) {
    components_.setRequested(row, true);
  }
  resyncSelection();
}

void InstallerController::applyPreset(const QString& name) {
  const QVariantList list = presets_.value(name).toList();
  if (list.isEmpty()) return;
  QStringList wanted;
  wanted.reserve(list.size());
  for (const QVariant& raw : list) wanted.append(raw.toString());
  for (int row = 0; row < components_.count(); ++row) {
    components_.setRequested(row, wanted.contains(components_.at(row)->name));
  }
  resyncSelection();
}

void InstallerController::setUseProbe(bool value) {
  if (use_probe_ == value) return;
  use_probe_ = value;
  emit stateChanged();
}

void InstallerController::setDeclaredIndex(int index) {
  if (index < 0 || index >= declarations_.size()) return;
  const QString next = declarations_.at(index);
  if (next == declared_) return;
  declared_ = next;
  emit stateChanged();
}

QStringList InstallerController::probeChannels() const {
  // 声明→通道映射来自后端；pac 是发现式通道，只有 channel_set() 真报告它时才带上。
  const QVariantList mapped = declaration_channels_.value(declared_).toList();
  if (mapped.isEmpty()) return channels_;
  QStringList result;
  for (const QVariant& raw : mapped) {
    const QString channel = raw.toString();
    if (channels_.contains(channel)) result.append(channel);
  }
  return result.isEmpty() ? channels_ : result;
}

void InstallerController::applySelection(const QStringList& selected) {
  // 以服务端闭包为准：被依赖的组件会被自动勾回（旧安装器的「被依赖保留」）。
  for (int row = 0; row < components_.count(); ++row) {
    components_.setRequested(row, selected.contains(components_.at(row)->name));
  }
}

int InstallerController::selectedCount() {
  int total = 0;
  for (int row = 0; row < components_.count(); ++row) {
    const InstallerComponentModel::Item* item = components_.at(row);
    if (item && item->requested) ++total;
  }
  return total;
}

void InstallerController::resyncSelection() {
  QStringList requested;
  for (int row = 0; row < components_.count(); ++row) {
    const InstallerComponentModel::Item* item = components_.at(row);
    if (item && item->requested) requested.append(item->name);
  }
  if (requested.isEmpty()) {
    total_bytes_.clear();
    added_notes_.clear();
    emit stateChanged();
    return;
  }
  request(QStringLiteral("tools.installer.resolve"), {{QStringLiteral("requested"), requested}});
}

void InstallerController::loadSourceReport() {
  // rank 在未先 load 时自动取最近一份报告（旧版「载入最近报告」同口径）。
  request(QStringLiteral("tools.installer.report.rank"), {});
}

void InstallerController::writeSourceSelection(bool confirmed) {
  if (source_sets_.isEmpty()) {
    source_status_ = i18n_ ? i18n_->text(QStringLiteral("tools.installer.sources_none"), {})
                           : QStringLiteral("no probe report");
    emit stateChanged();
    return;
  }
  // 二次确认：第一次只拿 needs_confirm，confirmed=true 才真的写盘。
  request(QStringLiteral("tools.installer.report.write"),
          {{QStringLiteral("sets"), source_sets_},
           {QStringLiteral("confirmed"), confirmed}});
}

void InstallerController::checkEnv() {
  operation_ = QStringLiteral("env");
  phase_ = QStringLiteral("running");
  env_lines_.clear();
  emit stateChanged();
  // 旧版 CheckWorker 先发毫秒级 quick(marker) 再跑 plan()；这里同口径。
  request(QStringLiteral("tools.installer.discover"), {});
  request(QStringLiteral("tools.installer.env"), {});
}

void InstallerController::startProbe() {
  operation_ = QStringLiteral("probe");
  phase_ = QStringLiteral("running");
  probe_lines_.clear();
  emit stateChanged();
  request(QStringLiteral("tools.installer.probe"),
          {{QStringLiteral("channels"), probeChannels()},
           {QStringLiteral("declared"), declared_}});
}

void InstallerController::startInstall(bool useProbe) {
  QStringList requested;
  for (int row = 0; row < components_.count(); ++row) {
    const InstallerComponentModel::Item* item = components_.at(row);
    if (item && item->requested) requested.append(item->name);
  }
  if (requested.isEmpty()) {
    setError(QStringLiteral("tools_installer_bad_selection"), {});
    return;
  }
  operation_ = QStringLiteral("install");
  phase_ = QStringLiteral("running");
  log_lines_ = 0;
  log_text_.clear();
  emit stateChanged();
  request(QStringLiteral("tools.installer.start"),
          {{QStringLiteral("components"), requested},
           {QStringLiteral("use_probe"), useProbe}});
}

void InstallerController::runVerify() {
  operation_ = QStringLiteral("verify");
  phase_ = QStringLiteral("running");
  verify_lines_.clear();
  emit stateChanged();
  request(QStringLiteral("tools.installer.verify"), {});
}

void InstallerController::refreshSpeakerSimilarity() {
  request(QStringLiteral("tools.installer.speaker_similarity"), {});
}

void InstallerController::installSpeakerSimilarity() {
  startOptionalComponentInstall(QStringLiteral("speaker_similarity"), {});
}

void InstallerController::importSpeakerSimilarity(const QString& archive_path) {
  startOptionalComponentInstall(QStringLiteral("speaker_similarity"), {{QStringLiteral("archive_path"), archive_path}});
}

void InstallerController::refreshAsrRuntime() {
  request(QStringLiteral("tools.installer.asr_runtime"), {});
}

void InstallerController::importAsrRuntime(const QString& archive_path) {
  startOptionalComponentInstall(QStringLiteral("asr_runtime"), {{QStringLiteral("archive_path"), archive_path}});
}

void InstallerController::importAsrModelPackage(const QString& engine, const QString& archive_path,
                                               const QString& variant) {
  QVariantMap payload{{QStringLiteral("engine"), engine}, {QStringLiteral("archive_path"), archive_path}};
  if (!variant.isEmpty()) payload.insert(QStringLiteral("variant"), variant);
  startOptionalComponentInstall(QStringLiteral("asr_runtime"), payload);
}

void InstallerController::startOptionalComponentInstall(const QString& operation, const QVariantMap& payload) {
  if (!client_ || busy_ || localGsvBusy() || asrModelsBusy()) return;
  operation_ = operation;
  phase_ = QStringLiteral("starting");
  optional_component_stage_.clear();
  if (operation == QLatin1String("asr_runtime")) {
    const QString target = payload.value(QStringLiteral("engine"), QStringLiteral("runtime")).toString();
    asr_installs_[target] = QVariantMap{{QStringLiteral("phase"), phase_}};
  }
  busy_ = true;
  error_code_.clear();
  error_detail_.clear();
  error_params_.clear();
  emit stateChanged();
  request(QStringLiteral("tools.installer.") + operation + QStringLiteral(".install"), payload);
}

void InstallerController::cancel() {
  if (!client_) return;
  client_->toolsRequest(QStringLiteral("tools.installer.cancel"), {},
                        [](bool, const QVariantMap&, const QString&, const QVariantMap&) {});
}

void InstallerController::refreshLog() {
  if (log_path_.isEmpty()) return;
  QFile file(log_path_);
  if (!file.open(QIODevice::ReadOnly)) return;
  const qint64 size = file.size();
  const qint64 keep = 64 * 1024;
  if (size > keep) file.seek(size - keep);
  const QString chunk = QString::fromUtf8(file.readAll());
  if (chunk == log_text_) return;
  log_text_ = chunk;
  emit stateChanged();
}

void InstallerController::applyEvent(const QVariantMap& payload) {
  const QString phase = text_of(payload, "phase");
  const QString operation = text_of(payload, "operation");
  const bool speaker_similarity = operation == QLatin1String("speaker_similarity");
  const bool asr_runtime = operation == QLatin1String("asr_runtime");
  if (!operation.isEmpty()) operation_ = operation;
  if (asr_runtime) {
    const QString target = text_of(payload, "install_target");
    if (target.isEmpty()) return;
    QVariantMap state = phase == QLatin1String("starting") ? QVariantMap{} : asr_installs_.value(target).toMap();
    state.insert(QStringLiteral("phase"), phase);
    for (const auto &key : {QStringLiteral("installer_phase"), QStringLiteral("message")})
      if (payload.contains(key)) state.insert(key, payload.value(key));
    if (phase == QLatin1String("failed")) {
      const QString message = text_of(payload, "message");
      state.insert(QStringLiteral("error"), text_of(payload, "installer_phase") == QLatin1String("error")
          && !message.isEmpty() ? message : text_of(payload, "detail"));
    }
    asr_installs_[target] = state;
    phase_ = phase;
    busy_ = phase == QLatin1String("starting") || phase == QLatin1String("running");
    if (phase == QLatin1String("done")) refreshAsrRuntime();
    emit stateChanged();
    return;
  }
  if (speaker_similarity && payload.contains(QStringLiteral("installer_phase")))
    optional_component_stage_ = text_of(payload, "installer_phase");
  if (payload.contains(QStringLiteral("log_path"))) log_path_ = text_of(payload, "log_path");
  if (payload.contains(QStringLiteral("lines"))) log_lines_ = payload.value(QStringLiteral("lines")).toInt();
  if (phase == QLatin1String("starting") || phase == QLatin1String("running")) {
    busy_ = true;
    phase_ = QStringLiteral("running");
    const QString inner = text_of(payload, "installer_phase");
    const QString component = text_of(payload, "component");
    if (!inner.isEmpty() && !component.isEmpty()) {
      const QString line = QStringLiteral("%1 %2 — %3").arg(inner, component,
                                                            text_of(payload, "message"));
      if (!verify_lines_.contains(line)) verify_lines_.append(line);
    }
    if (!log_path_.isEmpty()) refreshLog();
    emit stateChanged();
    return;
  }
  busy_ = false;
  phase_ = phase;
  if (!log_path_.isEmpty()) refreshLog();
  if (phase == QLatin1String("done")) {
    if (speaker_similarity) {
      speaker_similarity_.insert(QStringLiteral("installed"), true);
      refreshSpeakerSimilarity();
    }
    if (payload.contains(QStringLiteral("plan_rows"))) {
      env_lines_.clear();
      for (const QVariant& raw : payload.value(QStringLiteral("plan_rows")).toList()) {
        const QVariantMap row = raw.toMap();
        const QString status = text_of(row, "status");
        const QString mark = status == QLatin1String("installed") ? QStringLiteral("[ok] ")
                                                                 : QStringLiteral("[--] ");
        env_lines_.append(mark + text_of(row, "component") + " — "
                          + (text_of(row, "reason").isEmpty() ? status : text_of(row, "reason")));
      }
    }
    if (operation == QLatin1String("probe") && !text_of(payload, "report_path").isEmpty()) {
      probe_lines_.append(text_of(payload, "report_path"));
    }
    emit stateChanged();
    return;
  }
  if (phase == QLatin1String("failed") || phase == QLatin1String("cancelled")) {
    if (phase == QLatin1String("failed")) {
      QVariantMap params = payload;
      if (speaker_similarity && optional_component_stage_ == QLatin1String("error")
          && !text_of(payload, "message").isEmpty())
        params.insert(QStringLiteral("detail"), text_of(payload, "message"));
      setError(text_of(payload, "error_code"), params);
    }
    emit stateChanged();
  }
}

}  // namespace vocalis::app
