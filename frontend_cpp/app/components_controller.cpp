#include "app/components_controller.h"

#include "app/i18n_catalog.h"

namespace vocalis::app {
namespace {

QString text_of(const QVariantMap& map, const char* key) {
  return map.value(QLatin1String(key)).toString();
}

}  // namespace

ComponentModel::ComponentModel(QObject* parent) : QAbstractListModel(parent) {}

int ComponentModel::rowCount(const QModelIndex& parent) const {
  return parent.isValid() ? 0 : items_.size();
}

QVariant ComponentModel::data(const QModelIndex& index, int role) const {
  if (!index.isValid() || index.row() < 0 || index.row() >= items_.size()) return {};
  const Item& item = items_.at(index.row());
  switch (role) {
    case IdRole: return item.tool_id;
    case NameRole: return item.name;
    case StateRole: return item.state;
    case StateLabelRole: return item.state_label;
    case VersionRole: return item.version;
    case PathRole: return item.path;
    case DetailRole: return item.detail;
    case ReadyRole: return item.ready;
    case SizeRole: return item.size;
    default: return {};
  }
}

QHash<int, QByteArray> ComponentModel::roleNames() const {
  return {{IdRole, "toolId"}, {NameRole, "nameLabel"}, {StateRole, "rawState"},
          {StateLabelRole, "stateLabel"}, {VersionRole, "versionLabel"},
          {PathRole, "pathLabel"}, {DetailRole, "detailLabel"}, {ReadyRole, "ready"}, {SizeRole, "sizeLabel"}};
}

void ComponentModel::setItems(QVector<Item> items) {
  beginResetModel();
  items_ = std::move(items);
  endResetModel();
  emit countChanged();
}

ComponentsController::ComponentsController(ServiceClient* client, I18nCatalog* i18n,
                                           QObject* parent)
    : QObject(parent), client_(client), i18n_(i18n) {
  if (client_) connect(client_, &ServiceClient::toolsEvent, this, &ComponentsController::applyUsageEvent);
  if (i18n_) {
    connect(i18n_, &I18nCatalog::languageChanged, this, [this] {
      if (!loaded_) return;
      applyOverview(overview_);  // Translate the cached metadata; no new directory measurement.
    });
  }
}

QString ComponentsController::stateKey(const QString& state) {
  if (state == QLatin1String("builtin") || state == QLatin1String("registered")
      || state == QLatin1String("resources_ready") || state == QLatin1String("in_use")) {
    return QStringLiteral("components.state.ready");
  }
  if (state == QLatin1String("disabled")) return QStringLiteral("components.state.disabled");
  if (state == QLatin1String("not_installed")) return QStringLiteral("components.state.missing");
  if (state == QLatin1String("unconfigured")) return QStringLiteral("settings.components.local_unconfigured");
  if (state == QLatin1String("partially_ready")) return QStringLiteral("settings.components.local_partial");
  if (state == QLatin1String("missing_resources")) return QStringLiteral("settings.components.resource_missing");
  if (state == QLatin1String("capability_error")) return QStringLiteral("settings.components.local_unavailable");
  if (state == QLatin1String("asr_local_configured")) return QStringLiteral("asr.runtime.local_preferred");
  if (state == QLatin1String("asr_cpu_fallback")) return QStringLiteral("asr.runtime.cpu_fallback");
  return QStringLiteral("components.state.error");
}

void ComponentsController::reload() {
  if (!client_ || busy_) return;
  busy_ = true;
  const quint64 revision = overview_revision_;
  emit stateChanged();
  client_->flowRequest(QStringLiteral("components.overview"), {},
                       [this, revision](bool ok, const QVariantMap& payload, const QString& code,
                              const QVariantMap& params) {
                         busy_ = false;
                         if (revision != overview_revision_) {
                           reload();  // Discard an in-flight snapshot taken before the source changed.
                           return;
                         }
                         if (!ok) {
                           loaded_ = false;
                           error_code_ = code;
                           error_detail_ = params.value(QStringLiteral("detail")).toString();
                           emit stateChanged();
                           return;
                         }
                         error_code_.clear();
                         error_detail_.clear();
                         overview_stale_ = false;
                         applyOverview(payload);
                       });
}

void ComponentsController::applyOverview(const QVariantMap& payload) {
  overview_ = payload;
  QVector<ComponentModel::Item> items;
  const QVariantList rows = payload.value(QStringLiteral("items")).toList();
  items.reserve(rows.size());
  for (const QVariant& raw : rows) {
    QVariantMap row = raw.toMap();
    ComponentModel::Item item;
    item.tool_id = text_of(row, "tool_id");
    const auto measured = tools_measurements_.constFind(item.tool_id);
    const QString roots_key = QStringLiteral("roots");
    if (measured != tools_measurements_.cend() && measured->value(roots_key) == row.value(roots_key))
      row.insert(QStringLiteral("measurements"), measured->value(QStringLiteral("measurements")));
    item.name = text_of(row, "name");
    item.state = text_of(row, "state");
    item.version = text_of(row, "version");
    item.path = text_of(row, "path");
    const QStringList details = row.value(QStringLiteral("details")).toStringList();
    const bool local = text_of(row, "source") == QLatin1String("local");
    item.detail = details.join(local ? QStringLiteral("\n") : QStringLiteral(", "));
    if (local) {
      const QStringList missing = row.value(QStringLiteral("missing")).toStringList();
      if (!missing.isEmpty()) {
        if (!item.detail.isEmpty()) item.detail += QLatin1Char('\n');
        item.detail += label(QStringLiteral("settings.components.resource_missing"))
                    + QLatin1Char('\n') + missing.join(QLatin1Char('\n'));
      }
    }
    if (!text_of(row, "shared_with").isEmpty()) item.detail = label(QStringLiteral("settings.components.shared_note"));
    const QString profile = text_of(row, "component_profile");
    if (!profile.isEmpty()) item.detail += (item.detail.isEmpty() ? QString() : QStringLiteral("\n"))
        + (i18n_ ? i18n_->text(QStringLiteral("settings.components.identity"), {{QStringLiteral("profile"), profile}}) : profile);
    item.size = sizeLabel(row);
    item.ready = stateKey(item.state) == QLatin1String("components.state.ready");
    item.state_label = i18n_ ? i18n_->text(stateKey(item.state)) : item.state;
    const QHash<QString, QString> source_labels{
      {QStringLiteral("builtin"), QStringLiteral("settings.components.builtin")},
      {QStringLiteral("legacy"), QStringLiteral("settings.components.builtin")},
      {QStringLiteral("registered"), QStringLiteral("settings.components.registered")},
      {QStringLiteral("in_use"), QStringLiteral("settings.components.in_use")},
      {QStringLiteral("resources_ready"), QStringLiteral("settings.components.resource_ready")},
      {QStringLiteral("missing_resources"), QStringLiteral("settings.components.resource_missing")},
      {QStringLiteral("not_declared"), QStringLiteral("settings.components.not_declared")}};
    if (source_labels.contains(item.state)) item.state_label = label(source_labels.value(item.state));
    items.push_back(item);
  }
  items_.setItems(std::move(items));
  loaded_ = true;
  emit stateChanged();
}

QString ComponentsController::bytesLabel(const QVariant& value) const {
  if (!value.isValid() || value.isNull()) return label(QStringLiteral("settings.components.unknown"));
  double bytes = value.toDouble();
  const QStringList units{QStringLiteral("B"), QStringLiteral("KiB"), QStringLiteral("MiB"), QStringLiteral("GiB"), QStringLiteral("TiB")};
  int unit = 0;
  while (bytes >= 1024 && unit < units.size() - 1) { bytes /= 1024; ++unit; }
  return QString::number(bytes, 'f', 2) + QLatin1Char(' ') + units.at(unit);
}

QString ComponentsController::sizeLabel(const QVariantMap& row) const {
  if (!text_of(row, "shared_with").isEmpty()) return label(QStringLiteral("settings.components.shared_size"));
  const QVariantList measurements = row.value(QStringLiteral("measurements")).toList();
  if (measurements.isEmpty()) return label(QStringLiteral("settings.components.unknown"));
  qint64 bytes = 0;
  for (const QVariant& raw : measurements) {
    const QVariantMap measurement = raw.toMap();
    if (!measurement.value(QStringLiteral("complete")).toBool() || measurement.value(QStringLiteral("size_bytes")).isNull())
      return label(QStringLiteral("settings.components.incomplete"));
    bytes += measurement.value(QStringLiteral("size_bytes")).toLongLong();
  }
  return bytesLabel(bytes);
}

QString ComponentsController::toolsStatus() const {
  return tools_status_key_.isEmpty() ? QString() : label(tools_status_key_);
}

QStringList ComponentsController::projectOptions() const {
  QStringList options{label(QStringLiteral("settings.components.no_project"))};
  for (const QVariant& raw : project_entries_) options << text_of(raw.toMap(), "name");
  return options;
}

QString ComponentsController::projectPath() const {
  return project_index_ > 0 && project_index_ <= project_entries_.size()
      ? text_of(project_entries_.at(project_index_ - 1).toMap(), "path") : QString();
}

QString ComponentsController::projectStatus() const {
  if (!project_error_.isEmpty()) return project_error_;
  if (!project_status_key_.isEmpty()) return label(project_status_key_);
  if (project_measurement_.isEmpty()) return label(QStringLiteral("settings.components.no_project"));
  QString result = i18n_ ? i18n_->text(QStringLiteral("settings.components.project_measurement"),
      {{QStringLiteral("size"), bytesLabel(project_measurement_.value(QStringLiteral("size_bytes")))},
       {QStringLiteral("count"), project_measurement_.value(QStringLiteral("file_count"))},
       {QStringLiteral("time"), project_measurement_.value(QStringLiteral("measured_at"))}}) : QString();
  if (project_measurement_.value(QStringLiteral("cached")).toBool()) result += QLatin1Char('\n') + label(QStringLiteral("settings.components.cached"));
  if (!project_measurement_.value(QStringLiteral("complete")).toBool()) result += QLatin1Char('\n') + label(QStringLiteral("settings.components.incomplete"));
  for (const QVariant& raw : project_measurement_.value(QStringLiteral("errors")).toList()) {
    const QVariantMap error = raw.toMap();
    result += QLatin1Char('\n') + text_of(error, "path") + QStringLiteral(": ") + text_of(error, "error");
  }
  return result;
}

QVariantList ComponentsController::modelRows() const {
  QVariantList rows;
  for (const QVariant& raw : overview_.value(QStringLiteral("models")).toList()) {
    const QVariantMap row = raw.toMap();
    const QString state = text_of(row, "state");
    rows << QVariantMap{{QStringLiteral("version"), row.value(QStringLiteral("version"))},
      {QStringLiteral("sourcePath"), row.value(QStringLiteral("source_path"))},
      {QStringLiteral("state"), state},
      {QStringLiteral("stateLabel"), label(stateKey(state))},
      {QStringLiteral("trainingLabel"), label(stateKey(text_of(row, "training_state")))},
      {QStringLiteral("inferenceLabel"), label(stateKey(text_of(row, "inference_state")))},
      {QStringLiteral("trainingDetail"), row.value(QStringLiteral("training_detail"))},
      {QStringLiteral("inferenceDetail"), row.value(QStringLiteral("inference_detail"))},
      {QStringLiteral("missingLabel"), row.value(QStringLiteral("missing")).toStringList().join(QLatin1Char('\n'))}};
  }
  return rows;
}

QVariantMap ComponentsController::batchRecommendations() const {
  QVariantMap results;
  const QVariantMap recommendations = overview_.value(QStringLiteral("batch_recommendations")).toMap();
  for (auto it = recommendations.cbegin(); it != recommendations.cend(); ++it) {
    const QVariantMap values = it.value().toMap();
    results.insert(it.key(), values.value(QStringLiteral("gpt")).isNull()
        ? label(QStringLiteral("settings.components.batch_unknown"))
        : i18n_ ? i18n_->text(QStringLiteral("settings.components.batch_recommendation"),
            {{QStringLiteral("gpt"), values.value(QStringLiteral("gpt"))},
             {QStringLiteral("sovits"), values.value(QStringLiteral("sovits"))}}) : QString());
  }
  return results;
}

void ComponentsController::setActive(bool active) {
  if (active_ == active) return;
  active_ = active;
  if (active_) {
    const bool refresh_status = overview_stale_;
    if (!loaded_ || refresh_status) reload();
    loadProjects(!refresh_status);
    if (!refresh_status) refreshTools(false);
  } else {
    pending_project_measurement_ = false;
    cancelUsage(QStringLiteral("all"));
  }
}

void ComponentsController::refreshTools(bool force) {
  if (!client_ || tools_usage_busy_) return;
  tools_usage_busy_ = true;
  tools_request_id_ = QString::number(++request_counter_);
  tools_status_key_ = QStringLiteral("settings.components.reading");
  emit stateChanged();
  const QString request = tools_request_id_;
  client_->flowRequest(QStringLiteral("components.usage.start"),
      {{QStringLiteral("kind"), QStringLiteral("tools")}, {QStringLiteral("force"), force}, {QStringLiteral("request_id"), request}},
      [this, request](bool ok, const QVariantMap&, const QString& code, const QVariantMap& params) {
    if (request != tools_request_id_ || ok) return;
    tools_usage_busy_ = false;
    error_code_ = code; error_detail_ = params.value(QStringLiteral("detail")).toString();
    tools_status_key_.clear(); emit stateChanged();
  });
}

void ComponentsController::loadProjects(bool measure) {
  if (!client_) return;
  client_->flowRequest(QStringLiteral("components.projects"), {},
      [this, measure](bool ok, const QVariantMap& payload, const QString& code, const QVariantMap& params) {
    if (!active_) return;
    if (!ok) { project_error_ = i18n_ ? i18n_->message(code, params) : code; emit stateChanged(); return; }
    const QString old = projectPath();
    project_entries_ = payload.value(QStringLiteral("entries")).toList();
    project_index_ = 0;
    const QString preferred = old.isEmpty() ? text_of(payload, "current_path") : old;
    for (int i = 0; i < project_entries_.size(); ++i)
      if (text_of(project_entries_.at(i).toMap(), "path") == preferred) { project_index_ = i + 1; break; }
    if (projectPath() != old) project_measurement_.clear();
    emit stateChanged();
    if (measure && project_index_ > 0) measureProject(false);
  });
}

void ComponentsController::selectProject(int index) {
  if (index < 0 || index > project_entries_.size() || index == project_index_) return;
  project_index_ = index;
  project_measurement_.clear(); project_error_.clear(); project_status_key_.clear();
  emit stateChanged();
  if (project_usage_busy_) { pending_project_measurement_ = index > 0; pending_project_force_ = false; cancelUsage(QStringLiteral("project")); }
  else if (index > 0) beginProjectMeasurement(false);
}

void ComponentsController::measureProject(bool force) {
  if (projectPath().isEmpty()) return;
  if (project_usage_busy_) { pending_project_measurement_ = true; pending_project_force_ = force; cancelUsage(QStringLiteral("project")); return; }
  beginProjectMeasurement(force);
}

void ComponentsController::beginProjectMeasurement(bool force) {
  if (!client_ || projectPath().isEmpty()) return;
  project_usage_busy_ = true;
  project_request_id_ = QString::number(++request_counter_);
  project_status_key_ = QStringLiteral("settings.components.measuring"); project_error_.clear();
  const QString request = project_request_id_;
  const QString path = projectPath();
  emit stateChanged();
  client_->flowRequest(QStringLiteral("components.usage.start"),
      {{QStringLiteral("kind"), QStringLiteral("project")}, {QStringLiteral("path"), path},
       {QStringLiteral("force"), force}, {QStringLiteral("request_id"), request}},
      [this, request](bool ok, const QVariantMap&, const QString& code, const QVariantMap& params) {
    if (request != project_request_id_ || ok) return;
    project_usage_busy_ = false; project_status_key_.clear();
    project_error_ = i18n_ ? i18n_->message(code, params) : code;
    pending_project_measurement_ = false; emit stateChanged();
  });
}

void ComponentsController::cancelUsage(const QString& kind) {
  if (client_) client_->flowRequest(QStringLiteral("components.usage.cancel"), {{QStringLiteral("kind"), kind}}, nullptr);
}

void ComponentsController::cancelProject() {
  pending_project_measurement_ = false;
  if (project_usage_busy_) cancelUsage(QStringLiteral("project"));
}

void ComponentsController::applyUsageEvent(const QString& op, const QVariantMap& payload) {
  if (op == QLatin1String("components.gsv.changed")
      || op == QLatin1String("components.asr.models.changed")
      || (op == QLatin1String("tools.installer.state") && text_of(payload, "operation") == QLatin1String("asr_runtime"))) {
    const auto status = op == QLatin1String("components.gsv.changed")
        ? payload.value(QStringLiteral("detection")).toMap() : payload;
    const auto phase = text_of(status, "phase");
    if (phase != QLatin1String("done") && phase != QLatin1String("selected")
        && phase != QLatin1String("installed")) return;
    ++overview_revision_;
    overview_stale_ = true;
    // Home shares this projection even while the diagnostics tab is closed.
    if (active_ || loaded_) reload();
    return;
  }
  if (op != QLatin1String("components.state")) return;
  const QString kind = text_of(payload, "kind"), request = text_of(payload, "request_id"), phase = text_of(payload, "phase");
  const bool terminal = phase == QLatin1String("done") || phase == QLatin1String("failed") || phase == QLatin1String("cancelled");
  if (kind == QLatin1String("tools") && request == tools_request_id_) {
    if (!terminal) return;
    tools_usage_busy_ = false;
    tools_status_key_ = phase == QLatin1String("done") ? QStringLiteral("settings.components.logical_note") : QStringLiteral("settings.components.cancelled");
    if (phase == QLatin1String("done")) {
      const QVariantList measured = payload.value(QStringLiteral("result")).toMap().value(QStringLiteral("items")).toList();
      tools_measurements_.clear();
      for (const QVariant& raw : measured) {
        const QVariantMap row = raw.toMap();
        tools_measurements_.insert(text_of(row, "tool_id"), row);
      }
      if (loaded_ && !overview_stale_) applyOverview(overview_);
    } else if (phase == QLatin1String("failed")) { error_code_ = text_of(payload, "error_code"); error_detail_ = text_of(payload, "detail"); }
    emit stateChanged();
  } else if (kind == QLatin1String("project") && request == project_request_id_) {
    if (!terminal) return;
    project_usage_busy_ = false;
    if (text_of(payload, "path") == projectPath()) {
      project_status_key_.clear();
      if (phase == QLatin1String("done")) project_measurement_ = payload.value(QStringLiteral("result")).toMap().value(QStringLiteral("measurement")).toMap();
      else if (phase == QLatin1String("cancelled")) project_status_key_ = QStringLiteral("settings.components.cancelled");
      else project_error_ = text_of(payload, "detail");
    }
    emit stateChanged();
    if (active_ && pending_project_measurement_) { pending_project_measurement_ = false; beginProjectMeasurement(pending_project_force_); }
  }
}

QString ComponentsController::errorLabel() const {
  if (error_code_.isEmpty()) return QString();
  return i18n_ ? i18n_->message(error_code_, {{QStringLiteral("detail"), error_detail_}})
               : error_code_;
}

QString ComponentsController::label(const QString& key) const {
  return i18n_ ? i18n_->text(key) : key;
}

}  // namespace vocalis::app
