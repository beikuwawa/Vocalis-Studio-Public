#include "app/pack_controller.h"

#include <QTimer>
#include <QUrl>
#include <QDir>
#include <QFileInfo>
#include <QPointer>

#include "app/i18n_catalog.h"
#include "app/service_client.h"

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

QVariantMap map_of(const QVariantMap& map, const char* key) {
  return map.value(QLatin1String(key)).toMap();
}

//: 日志保留行数（服务只回行文本；面板自己滚掉最旧的）。
constexpr int kLogLines = 300;

}  // namespace

PackController::PackController(ServiceClient* client, I18nCatalog* i18n, QObject* parent)
    : QObject(parent), client_(client), i18n_(i18n), issues_(i18n, this) {
  log_timer_.setSingleShot(true);
  connect(&log_timer_, &QTimer::timeout, this, [this] { emit logChanged(); });
  if (client_) {
    connect(client_, &ServiceClient::projectOpened, this, [this] {
      ++project_generation_;
      requested_language_ = client_->openedCategory() == QLatin1String("air") ? client_->openedLanguage() : QString();
      session_path_.clear();
      applied_generation_ = -1;
      if (active_) ensureSession();
    });
    connect(client_, &ServiceClient::packEvent, this, &PackController::applyEvent);
    connect(client_, &ServiceClient::toolsEvent, this,
            [this](const QString& op, const QVariantMap& state) {
      if (op == QLatin1String("tools.patch.state") && client_->patchProject()
          && text_of(state, "operation") == "publish" && text_of(state, "phase") == "done"
          && text_of(map_of(state, "result"), "work_id") == client_->openedProjectId()) {
        const auto result = map_of(state, "result");
        update_output_ = QDir::cleanPath(text_of(result, "directory"));
        update_silence_count_ = int_of(result, "silence");
        session_path_.clear();
        applied_generation_ = -1;  // A new output directory must get its own audit.
      }
    });
  }
  if (i18n_) {
    // 切语言：所有渲染文案按目录现算（面板不重建、不 retranslate）。
    connect(i18n_, &I18nCatalog::languageChanged, this, [this] {
      emit stateChanged();
      emit sessionChanged();
      emit jobChanged();
      emit confirmChanged();
      emit rowsChanged();
    });
  }
}

PackController::~PackController() = default;

PackIssueModel* PackController::issues() const {
  return const_cast<PackIssueModel*>(&issues_);
}

// ---------------------------------------------------------------- 惰性接管

void PackController::setActive(bool active) {
  if (active_ == active) return;
  active_ = active;
  if (!active_) return;
  if (has_project_ && client_ && client_->openedPath() == session_path_
      && applied_generation_ == project_generation_ && initial_inspection_) {
    inspectNewSession();
    return;
  }
  if (has_project_ && airProject() && client_ && client_->openedPath() == session_path_
      && applied_generation_ == project_generation_) {
    request(QStringLiteral("pack.state"), {{QStringLiteral("returning"), true}},
            [this](bool ok, const QVariantMap& state, const QString&, const QVariantMap&) {
              if (ok) applySnapshot(state);
            });
  } else {
    ensureSession();
  }
}

bool PackController::setProjectLanguage(const QString& language) {
  if (!client_ || client_->openedCategory() != QLatin1String("air")) return true;
  if (language != QLatin1String("zh") && language != QLatin1String("jp")
      && language != QLatin1String("en") && language != QLatin1String("ru")) return false;
  if (requested_language_ == language) return true;
  if (busy_) return false;
  requested_language_ = language;
  ++project_generation_;
  session_path_.clear();
  applied_generation_ = -1;
  if (active_) ensureSession();
  return true;
}

void PackController::ensureSession() {
  if (!client_) return;
  const QString path = client_->openedPath();
  if (path.isEmpty()) {
    clearSession();
    return;
  }
  if (!session_path_.isEmpty() && session_path_ == path
      && applied_generation_ == project_generation_) {
    return;  // 已应用：切回页面不再发请求
  }
  if (busy_) return;
  clearSession();
  session_path_ = path;
  applied_generation_ = project_generation_;
  QVariantMap context{{QStringLiteral("path"), path},
                       {QStringLiteral("project_id"), client_->openedProjectId()}};
  if (client_->openedCategory() == QLatin1String("air")) {
    if (requested_language_.isEmpty()) requested_language_ = client_->openedLanguage();
    context.insert(QStringLiteral("language"), requested_language_);
  }
  request(QStringLiteral("pack.session.open"), context,
          [this](bool ok, const QVariantMap& payload, const QString& code,
                 const QVariantMap& params) {
            if (!ok) {
              setError(code, params, text_of(params, "detail"));
              clearSession();
              return;
            }
            has_project_ = true;
            applySnapshot(payload);
            initial_inspection_ = true;
            if (active_) inspectNewSession();
          });
}

void PackController::inspectNewSession() {
  initial_inspection_ = false;
  if (busy_) return;
  if (category_ == QLatin1String("land"))
    request(QStringLiteral("pack.fmod.inspect"), {}, nullptr);
  else
    runAudit();
}

void PackController::clearSession() {
  has_project_ = false;
  project_name_.clear();
  category_.clear();
  language_.clear();
  audit_state_.clear();
  audit_ready_ = audit_total_ = audit_issue_count_ = 0;
  audit_aligned_ = false;
  audit_error_.clear();
  audit_signature_.clear();
  audit_groups_.clear();
  issue_query_.clear();
  ++issue_request_generation_;
  issue_rows_busy_ = false;
  issue_rows_error_.clear();
  audit_mode_index_ = issue_offset_ = issue_matched_ = 0;
  audit_section_.clear(); audit_category_.clear();
  selected_issue_ = -1; selected_issue_key_.clear();
  distribution_applicable_ = false;
  distribution_ready_ = false;
  distribution_satisfied_ = false;
  distribution_ready_count_ = distribution_missing_count_ = distribution_invalid_count_ = 0;
  distribution_signature_.clear();
  external_.clear();
  completed_bank_candidates_.clear();
  fmod_.clear();
  group_gains_.clear();
  kill_count_ = 0;
  saving_gain_ = false;
  mapping_.clear();
  land_asset_build_.clear();
  land_asset_report_.clear();
  all_output_path_.clear();
  published_root_.clear();
  bank_directory_.clear();
  last_build_.clear();
  job_.clear();
  blockers_.clear();
  can_build_ = false;
  busy_ = building_ = false;
  job_operation_.clear();
  job_status_.clear();
  job_done_ = job_total_ = 0;
  log_lines_.clear();
  pending_ = PendingNone;
  confirm_kind_ = ConfirmNone;
  land_missing_job_id_.clear();
  land_missing_count_ = 0;
  confirm_summary_.clear();
  confirm_signature_.clear(); confirm_targets_.clear(); confirm_items_.clear();
  confirm_source_.clear();
  confirm_details_error_.clear();
  ++confirm_request_generation_;
  confirm_details_busy_ = confirm_details_loaded_ = false;
  confirm_offset_ = confirm_returned_ = confirm_matched_ = 0;
  issues_.clear();
  emit sessionChanged();
  emit stateChanged();
  emit jobChanged();
  emit logChanged();
  emit confirmChanged();
  emit rowsChanged();
}

// ---------------------------------------------------------------- 快照投影

void PackController::applySnapshot(const QVariantMap& snapshot) {
  has_project_ = !text_of(snapshot, "path").isEmpty();
  project_name_ = text_of(snapshot, "name");
  category_ = text_of(snapshot, "category");
  language_ = text_of(snapshot, "language");
  group_gains_ = map_of(snapshot, "group_gains_db");
  kill_count_ = int_of(snapshot, "kill_count");

  const QVariantMap audit = map_of(snapshot, "audit");
  const QString previous_signature = audit_signature_;
  audit_signature_ = text_of(audit, "signature");
  audit_groups_ = audit.value(QStringLiteral("groups")).toList();
  if (!sectionIds().contains(audit_section_)) { audit_section_.clear(); audit_category_.clear(); }
  if (!categoryIds().contains(audit_category_)) audit_category_.clear();
  audit_state_ = text_of(audit, "state");
  audit_ready_ = int_of(audit, "ready");
  audit_total_ = int_of(audit, "total");
  audit_aligned_ = bool_of(audit, "alignment_ok");
  audit_issue_count_ = int_of(audit, "issue_count");
  const QVariantList errors = audit.value(QStringLiteral("errors")).toList();
  audit_error_ = errors.isEmpty() ? QString() : errors.first().toString();
  // The short legacy summary remains usable by the old global tool hub. A
  // signed project audit is read via audit.rows, never reconstructed from 40.
  if (audit_signature_.isEmpty()) {
    QVector<PackIssueModel::Item> rows;
    for (const QVariant& raw : audit.value(QStringLiteral("issues")).toList()) {
      const QVariantMap row = raw.toMap();
      PackIssueModel::Item item;
      item.status = text_of(row, "status");
      item.trigger = text_of(row, "trigger");
      if (item.trigger.isEmpty()) item.trigger = text_of(row, "filename");
      item.expected_path = text_of(row, "expected_path");
      item.current_path = text_of(row, "current_path");
      item.message = text_of(row, "message");
      rows.push_back(item);
    }
    issue_matched_ = rows.size();
    issues_.setItems(std::move(rows));
  }
  if (previous_signature != audit_signature_) issue_offset_ = 0;

  const QVariantMap distribution = map_of(snapshot, "distribution");
  external_ = map_of(snapshot, "external");
  completed_bank_candidates_ = snapshot.value(QStringLiteral("completed_bank_candidates")).toList();
  distribution_applicable_ = bool_of(distribution, "applicable");
  distribution_satisfied_ = bool_of(distribution, "already_satisfied");
  distribution_signature_ = text_of(distribution, "signature");
  distribution_ready_ = text_of(distribution, "state") == QLatin1String("ready");
  const QVariantMap counts = map_of(distribution, "counts");
  distribution_ready_count_ = counts.value(QStringLiteral("ready")).toInt();
  distribution_missing_count_ = counts.value(QStringLiteral("missing")).toInt();
  distribution_invalid_count_ = counts.value(QStringLiteral("invalid")).toInt();

  fmod_ = map_of(snapshot, "fmod");
  mapping_ = map_of(fmod_, "mapping");
  if (text_of(fmod_, "state") == QLatin1String("checking")) {
    if (pending_ == PendingSyncPreview) pending_ = PendingNone;
    if (confirm_kind_ == ConfirmSync) cancelConfirm();
  }
  all_output_path_ = text_of(snapshot, "all_output_path");
  published_root_ = text_of(map_of(snapshot, "audit"), "root");
  bank_directory_ = text_of(snapshot, "bank_directory");
  last_build_ = map_of(snapshot, "last_build");
  land_asset_build_ = map_of(last_build_, "land_assets");
  land_asset_report_ = text_of(last_build_, "land_asset_report");

  can_build_ = bool_of(snapshot, "can_build");
  blockers_.clear();
  for (const QVariant& blocker : snapshot.value(QStringLiteral("blockers")).toList()) {
    blockers_ << blocker.toString();
  }

  if (log_lines_.isEmpty()) {
    for (const QVariant& line : snapshot.value(QStringLiteral("log_tail")).toList()) {
      log_lines_ << line.toString();
    }
    if (log_lines_.size() > kLogLines) log_lines_ = log_lines_.mid(log_lines_.size() - kLogLines);
    emit logChanged();
  }

  applyJob(map_of(snapshot, "job"));
  const QVariantMap missing_confirmation = map_of(snapshot, "land_missing_confirmation");
  const QString missing_job = text_of(missing_confirmation, "job_id");
  const int missing_count = int_of(missing_confirmation, "missing_count");
  if (category_ == QLatin1String("land") && building_ && !missing_job.isEmpty() && missing_count > 0) {
    // State refreshes can repeat before the worker consumes the choice.
    if (missing_job != land_missing_job_id_) {
      land_missing_job_id_ = missing_job;
      land_missing_count_ = missing_count;
      confirm_kind_ = ConfirmLandMissing;
      confirm_summary_.clear();
      emit confirmChanged();
    }
  } else if (confirmIsLandMissing()) {
    confirm_kind_ = ConfirmNone;
    emit confirmChanged();
  }
  emit sessionChanged();
  emit stateChanged();
  emit rowsChanged();
  if (active_ && !audit_signature_.isEmpty()) readIssueRows();

  // 预览请求的确认弹窗：只在**用户主动预览**后弹（链路续跑不弹）。
  if (pending_ == PendingAssociation && !busy_) {
    pending_ = PendingNone;
    if (distribution_applicable_ && canSync()) syncPreview();
  } else if (pending_ == PendingSyncPreview && !busy_) {
    pending_ = PendingNone;
    if (bool_of(mapping_, "can_synchronize")) {
      confirm_kind_ = ConfirmSync;
      confirm_signature_ = text_of(mapping_, "signature");
      const int total = int_of(mapping_, "mapping_count");
      const int same = int_of(mapping_, "matched_count");
      const int overwrites = int_of(mapping_, "mismatch_count");
      const int copies = total > same ? total - same : 0;
      confirm_summary_ = i18n_
                             ? i18n_->text(QStringLiteral("pack.confirm.sync.summary"),
                                           {{QStringLiteral("copies"), copies},
                                            {QStringLiteral("overwrites"), overwrites},
                                            {QStringLiteral("same"), same}})
                             : QString();
      emit confirmChanged();
    } else {
      setError(QStringLiteral("pack_not_ready"),
               {{QStringLiteral("reason"), QStringLiteral("fmod_mapping_unverified")}},
               text_of(mapping_, "message"));
    }
  } else if (pending_ == PendingDistributionPreview && !busy_) {
    pending_ = PendingNone;
    if (distribution_ready_) {
      confirm_kind_ = ConfirmDistribution;
      confirm_signature_ = distribution_signature_;
      confirm_offset_ = 0;
      confirm_details_loaded_ = false;
      confirm_details_error_.clear(); confirm_source_.clear();
      confirm_items_.clear(); confirm_targets_.clear();
      int expected = 0, missing = 0, overwrites = 0;
      for (const QVariant& raw : distribution.value(QStringLiteral("targets")).toList()) {
        const QVariantMap target = raw.toMap();
        expected += int_of(target, "expected");
        missing += int_of(target, "missing");
        overwrites += int_of(target, "overwrites");
      }
      confirm_summary_ =
          i18n_ ? i18n_->text(QStringLiteral("pack.confirm.dist.summary"),
                              {{QStringLiteral("expected"), expected},
                               {QStringLiteral("missing"), missing},
                               {QStringLiteral("overwrites"), overwrites}})
                : QString();
      emit confirmChanged();
      readConfirmDetails();
    } else {
      setError(QStringLiteral("pack_not_ready"),
               {{QStringLiteral("reason"), QStringLiteral("distribution_required")}}, QString());
    }
  } else if (pending_ == PendingExternalPreview && !busy_) {
    pending_ = PendingNone;
    if (bool_of(external_, "ok") && text_of(external_, "state") == QLatin1String("ready")) {
      confirm_kind_ = ConfirmExternal;
      confirm_signature_ = text_of(external_, "signature");
      confirm_items_ = external_.value(QStringLiteral("receipts")).toList();
      confirm_targets_.clear();
      confirm_details_error_.clear(); confirm_source_.clear();
      confirm_details_loaded_ = true;
      confirm_details_busy_ = false;
      confirm_summary_ = i18n_ ? i18n_->text(QStringLiteral("pack.page.external_summary"),
          {{QStringLiteral("source"), text_of(external_, "source_root")},
           {QStringLiteral("count"), int_of(external_, "receipt_count")}}) : QString();
      emit confirmChanged();
    } else {
      setError(QStringLiteral("pack_not_ready"), {{QStringLiteral("reason"), QStringLiteral("external_preview_unavailable")}}, QString());
    }
  }
}

void PackController::applyJob(const QVariantMap& job) {
  job_ = job;
  job_operation_ = text_of(job, "operation");
  job_status_ = text_of(job, "status");
  job_done_ = int_of(job, "progress_done");
  job_total_ = int_of(job, "progress_total");
  const bool running = job_status_ == QLatin1String("running");
  busy_ = running;
  building_ = running && job_operation_ == QLatin1String("fmod_build");
  emit jobChanged();
  emit stateChanged();
}

void PackController::applyEvent(const QString& op, const QVariantMap& payload) {
  if (client_ && !matchesContext(payload)) return;
  if (op == QLatin1String("pack.state")) {
    applySnapshot(payload);
    return;
  }
  if (op == QLatin1String("pack.job")) {
    applyJob(payload);
    if (text_of(payload, "operation") == QLatin1String("synchronize_fmod_assets")
        && text_of(payload, "status") == QLatin1String("succeeded")
        && !text_of(payload, "open_all_path").isEmpty()) {
      emit openDirectoryRequested(text_of(payload, "open_all_path"));
    }
    if (text_of(payload, "status") == QLatin1String("failed")) {
      // 核对/检查失败已由各自卡片的状态文案承载（auditNoteText / fmodMessageText），
      // 不再叠一条「打包操作失败」横幅，避免同一原因两处措辞。
      const QString operation = text_of(payload, "operation");
      if (operation != QLatin1String("check_products")
          && operation != QLatin1String("inspect_fmod")) {
        // params 里带 detail：目录模板 {detail} 才能渲染出后端原文（与 rep 失败同口径）。
        setError(text_of(payload, "code"),
                 {{QStringLiteral("detail"), text_of(payload, "detail")}},
                 text_of(payload, "detail"));
      }
    }
    return;
  }
  if (op == QLatin1String("pack.log")) {
    appendLog(text_of(payload, "line"));
  }
}

void PackController::appendLog(const QString& line) {
  if (line.isEmpty()) return;
  log_lines_ << line;
  if (log_lines_.size() > kLogLines) log_lines_ = log_lines_.mid(log_lines_.size() - kLogLines);
  if (!log_timer_.isActive()) log_timer_.start(0);  // 本轮末合并一次，构建刷屏不风暴
}

// ---------------------------------------------------------------- 动作

void PackController::request(const QString& op, const QVariantMap& payload,
                             const Reply& on_reply) {
  if (!client_) return;
  const int generation = project_generation_;
  const QString project = client_->openedProjectId(), path = client_->openedPath();
  const QString language = requested_language_;
  QVariantMap frozen = payload;
  frozen.insert(QStringLiteral("project_id"), project);
  if (client_->openedCategory() == QLatin1String("air")) frozen.insert(QStringLiteral("language"), language);
  const QPointer<PackController> guard(this);
  client_->packRequest(op, frozen,
                       [this, guard, generation, project, path, language, on_reply](bool ok, const QVariantMap& payload_out,
                                        const QString& code, const QVariantMap& params) {
                         if (!guard || project_generation_ != generation || !client_
                             || client_->openedProjectId() != project || client_->openedPath() != path
                             || requested_language_ != language) return;
                         if (!ok) {
                           setError(code, params, text_of(params, "detail"));
                         } else if (!error_code_.isEmpty() || !error_detail_.isEmpty()) {
                           // 任一动作成功即清掉上一次的失败横幅（服务已回到可信态）。
                           error_code_.clear();
                           error_params_.clear();
                           error_detail_.clear();
                         }
                         if (on_reply) on_reply(ok, payload_out, code, params);
                         emit stateChanged();
                       });
}

void PackController::refresh() {
  if (!has_project_) return;
  request(QStringLiteral("pack.state"), {},
          [this](bool ok, const QVariantMap& payload, const QString&, const QVariantMap&) {
            if (ok) applySnapshot(payload);
          });
}

bool PackController::matchesContext(const QVariantMap& payload) const {
  if (!client_) return true;
  const QString path = payload.value(QStringLiteral("project_path"), payload.value(QStringLiteral("path"))).toString();
  return text_of(payload, "project_id") == client_->openedProjectId()
      && QDir::cleanPath(path) == QDir::cleanPath(client_->openedPath())
      && (client_->openedCategory() != QLatin1String("air") || text_of(payload, "language") == requested_language_);
}

QVariantMap PackController::issueQuery() const {
  return {{QStringLiteral("expected_signature"), audit_signature_},
          {QStringLiteral("mode"), audit_mode_index_ == 1 ? QStringLiteral("all") : QStringLiteral("issues")},
          {QStringLiteral("section"), audit_section_}, {QStringLiteral("category"), audit_category_},
          {QStringLiteral("offset"), issue_offset_}, {QStringLiteral("limit"), 120}};
}

void PackController::readIssueRows(bool force) {
  if (!active_ || !has_project_ || audit_signature_.isEmpty()) return;
  const QVariantMap query = issueQuery();
  if (!force && query == issue_query_) return;
  issue_query_ = query;
  const quint64 generation = ++issue_request_generation_;
  const QString signature = audit_signature_;
  issue_rows_busy_ = true;
  issue_rows_error_.clear();
  emit rowsChanged();
  request(QStringLiteral("pack.audit.rows"), query,
      [this, generation, signature](bool ok, const QVariantMap& payload, const QString& code, const QVariantMap& params) {
        if (generation != issue_request_generation_) return;
        issue_rows_busy_ = false;
        if (!ok || !matchesContext(payload) || text_of(payload, "signature") != signature) {
          issue_rows_error_ = ok ? (i18n_ ? i18n_->text(QStringLiteral("pack.page.rows_stale")) : QString())
              : i18n_ ? i18n_->message(code, params) : code;
          emit rowsChanged();
          return;
        }
        QVector<PackIssueModel::Item> rows;
        for (const QVariant& raw : payload.value(QStringLiteral("items")).toList()) {
          const QVariantMap row = raw.toMap();
          PackIssueModel::Item item;
          item.status = text_of(row, "status");
          item.filename = text_of(row, "filename");
          item.trigger = !item.filename.isEmpty() ? item.filename : text_of(row, "trigger");
          if (item.trigger.isEmpty()) item.trigger = text_of(row, "item_id");
          item.expected_path = text_of(row, "expected_path"); item.current_path = text_of(row, "current_path");
          item.row_key = text_of(row, "row_key"); item.item_id = text_of(row, "item_id");
          item.section = row.value(QStringLiteral("display_section"), row.value(QStringLiteral("section"))).toString();
          item.category = text_of(row, "category"); item.message = text_of(row, "message");
          rows.push_back(item);
        }
        issues_.setItems(std::move(rows));
        audit_groups_ = payload.value(QStringLiteral("groups")).toList();
        issue_matched_ = int_of(payload, "matched");
        issue_offset_ = int_of(payload, "offset");
        selected_issue_ = issues_.rowForKey(selected_issue_key_);
        if (selected_issue_ < 0) selected_issue_key_.clear();
        emit rowsChanged();
      });
}

QStringList PackController::sectionIds() const {
  QStringList ids{QString()};
  for (const QVariant& raw : audit_groups_) {
    QString section = text_of(raw.toMap(), "section");
    if (section == QLatin1String("information") || section == QLatin1String("situation") || section == QLatin1String("additional_01")) section = QStringLiteral("radio");
    if ((section == QLatin1String("crew") || section == QLatin1String("radio")) && !ids.contains(section)) ids << section;
  }
  return ids;
}

QStringList PackController::categoryIds() const {
  QStringList ids{QString()};
  for (const QVariant& raw : audit_groups_) {
    const QVariantMap group = raw.toMap();
    QString section = text_of(group, "section");
    if (section == QLatin1String("information") || section == QLatin1String("situation") || section == QLatin1String("additional_01")) section = QStringLiteral("radio");
    const QString category = text_of(group, "category");
    if (!category.isEmpty() && (audit_section_.isEmpty() || section == audit_section_) && !ids.contains(category)) ids << category;
  }
  return ids;
}

QString PackController::categoryName(const QString& category) const {
  if (i18n_ && (category == QLatin1String("information") || category == QLatin1String("situation")))
    return i18n_->text(QStringLiteral("workbench.category.") + category) + QStringLiteral(" / ") + category;
  return category;
}

QStringList PackController::auditSectionOptions() const {
  QStringList options{i18n_ ? i18n_->text(QStringLiteral("pack.page.all_sections")) : QString()};
  const QStringList ids = sectionIds();
  for (int i = 1; i < ids.size(); ++i) {
    int total = 0, ready = 0;
    for (const QVariant& raw : audit_groups_) {
      const QVariantMap group = raw.toMap();
      QString section = text_of(group, "section");
      if (section == QLatin1String("information") || section == QLatin1String("situation") || section == QLatin1String("additional_01")) section = QStringLiteral("radio");
      if (section == ids[i]) { total += int_of(group, "total"); ready += int_of(group, "ready"); }
    }
    options << (i18n_ ? i18n_->text(QStringLiteral("pack.page.filter_count"),
        {{QStringLiteral("category"), i18n_->text(QStringLiteral("workbench.section.") + ids[i])},
         {QStringLiteral("ready"), ready}, {QStringLiteral("total"), total}}) : ids[i]);
  }
  return options;
}

QStringList PackController::auditCategoryOptions() const {
  QStringList options{i18n_ ? i18n_->text(QStringLiteral("pack.page.all_categories")) : QString()};
  const QStringList ids = categoryIds();
  for (int i = 1; i < ids.size(); ++i) {
    int total = 0, ready = 0;
    for (const QVariant& raw : audit_groups_) {
      const QVariantMap group = raw.toMap();
      QString section = text_of(group, "section");
      if (section == QLatin1String("information") || section == QLatin1String("situation") || section == QLatin1String("additional_01")) section = QStringLiteral("radio");
      if (text_of(group, "category") == ids[i] && (audit_section_.isEmpty() || section == audit_section_)) { total += int_of(group, "total"); ready += int_of(group, "ready"); }
    }
    options << (i18n_ ? i18n_->text(QStringLiteral("pack.page.filter_count"),
        {{QStringLiteral("category"), categoryName(ids[i])}, {QStringLiteral("ready"), ready}, {QStringLiteral("total"), total}}) : ids[i]);
  }
  return options;
}

int PackController::auditSectionIndex() const { return qMax(0, sectionIds().indexOf(audit_section_)); }
int PackController::auditCategoryIndex() const { return qMax(0, categoryIds().indexOf(audit_category_)); }
void PackController::setAuditMode(int index) {
  if (index < 0 || index > 1 || index == audit_mode_index_) return;
  audit_mode_index_ = index; issue_offset_ = 0; emit rowsChanged(); readIssueRows();
}
void PackController::setAuditSection(int index) {
  const QStringList ids = sectionIds();
  if (index < 0 || index >= ids.size() || ids[index] == audit_section_) return;
  audit_section_ = ids[index]; audit_category_.clear(); issue_offset_ = 0; emit rowsChanged(); readIssueRows();
}
void PackController::setAuditCategory(int index) {
  const QStringList ids = categoryIds();
  if (index < 0 || index >= ids.size() || ids[index] == audit_category_) return;
  audit_category_ = ids[index]; issue_offset_ = 0; emit rowsChanged(); readIssueRows();
}
void PackController::previousIssues() { if (issueCanPrev()) { issue_offset_ = qMax(0, issue_offset_ - 120); readIssueRows(); } }
void PackController::nextIssues() { if (issueCanNext()) { issue_offset_ += 120; readIssueRows(); } }
void PackController::reloadIssueRows() { readIssueRows(true); }
void PackController::selectIssue(int row) {
  if (issue_rows_busy_ || row < 0 || row >= issues_.count()) return;
  selected_issue_ = row; selected_issue_key_ = issues_.itemAt(row).row_key; emit rowsChanged();
}

QString PackController::issuePageText() const {
  if (!issue_matched_ || audit_state_ == QLatin1String("failed")) return {};
  return i18n_ ? i18n_->text(QStringLiteral("land.page"),
      {{QStringLiteral("from"), issues_.count() ? issue_offset_ + 1 : 0},
       {QStringLiteral("to"), issue_offset_ + issues_.count()}, {QStringLiteral("total"), issue_matched_}}) : QString();
}

QString PackController::selectedIssueDetails() const {
  if (!i18n_) return QString();
  if (selected_issue_ < 0) return i18n_->text(QStringLiteral("pack.page.select_issue"));
  const auto item = issues_.itemAt(selected_issue_);
  return i18n_->text(QStringLiteral("pack.page.issue_detail"),
      {{QStringLiteral("trigger"), item.trigger},
       {QStringLiteral("expected"), item.expected_path.isEmpty() ? i18n_->text(QStringLiteral("pack.page.not_applicable")) : item.expected_path},
       {QStringLiteral("current"), item.current_path.isEmpty() ? i18n_->text(QStringLiteral("pack.page.none")) : item.current_path},
       {QStringLiteral("message"), issues_.data(issues_.index(selected_issue_, 0), PackIssueModel::MessageRole)}});
}

bool PackController::canOpenSelectedIssue() const {
  if (busy_ || issue_rows_busy_ || selected_issue_ < 0) return false;
  const auto item = issues_.itemAt(selected_issue_);
  return !item.current_path.isEmpty() || !item.expected_path.isEmpty();
}

QString PackController::selectedIssueDirectory() const {
  if (!canOpenSelectedIssue()) return QString();
  const auto item = issues_.itemAt(selected_issue_);
  const QString path = (item.current_path.isEmpty() ? item.expected_path : item.current_path).split(QLatin1Char('\n')).first();
  QFileInfo target(path);
  QString directory = target.isDir() ? target.absoluteFilePath() : target.absolutePath();
  while (!QFileInfo::exists(directory)) {
    const QString parent = QFileInfo(directory).absolutePath();
    if (parent == directory) break;
    directory = parent;
  }
  return directory;
}

QString PackController::fmodOutputsText() const {
  QStringList paths;
  for (const QVariant& path : fmod_.value(QStringLiteral("output_paths")).toList()) paths << path.toString();
  return i18n_ ? paths.isEmpty() ? i18n_->text(QStringLiteral("pack.page.outputs_unknown"))
      : i18n_->text(QStringLiteral("pack.page.outputs"), {{QStringLiteral("paths"), paths.join(QLatin1Char('\n'))}}) : QString();
}

void PackController::externalPreview() {
  if (!canPreviewExternal()) return;
  pending_ = PendingExternalPreview;
  request(QStringLiteral("pack.external.preview"), {}, [this](bool ok, const QVariantMap&, const QString&, const QVariantMap&) {
    if (!ok) pending_ = PendingNone;
  });
}

void PackController::readConfirmDetails() {
  if (confirm_kind_ != ConfirmDistribution || confirm_signature_.isEmpty()) return;
  const quint64 generation = ++confirm_request_generation_;
  const QString signature = confirm_signature_;
  confirm_details_busy_ = true; confirm_details_error_.clear(); emit confirmChanged();
  request(QStringLiteral("pack.distribution.details"),
      {{QStringLiteral("expected_input_signature"), signature}, {QStringLiteral("offset"), confirm_offset_}, {QStringLiteral("limit"), 120}},
      [this, generation, signature](bool ok, const QVariantMap& payload, const QString& code, const QVariantMap& params) {
        if (generation != confirm_request_generation_ || confirm_kind_ != ConfirmDistribution || confirm_signature_ != signature) return;
        confirm_details_busy_ = false;
        if (!ok || !matchesContext(payload) || text_of(payload, "signature") != signature) {
          confirm_details_loaded_ = false;
          confirm_details_error_ = ok ? (i18n_ ? i18n_->text(QStringLiteral("pack.page.rows_stale")) : QString()) : i18n_ ? i18n_->message(code, params) : code;
          emit confirmChanged(); return;
        }
        confirm_source_ = text_of(payload, "source_root");
        confirm_targets_ = payload.value(QStringLiteral("targets")).toList();
        confirm_items_ = payload.value(QStringLiteral("items")).toList();
        confirm_offset_ = int_of(payload, "offset"); confirm_returned_ = int_of(payload, "returned"); confirm_matched_ = int_of(payload, "matched");
        confirm_details_loaded_ = true; emit confirmChanged();
      });
}

void PackController::previousConfirmDetails() { if (confirmCanPrev()) { confirm_offset_ = qMax(0, confirm_offset_ - 120); readConfirmDetails(); } }
void PackController::nextConfirmDetails() { if (confirmCanNext()) { confirm_offset_ += 120; readConfirmDetails(); } }

QString PackController::confirmPageText() const {
  return i18n_ && confirm_kind_ == ConfirmDistribution ? i18n_->text(QStringLiteral("land.page"),
      {{QStringLiteral("from"), confirm_returned_ ? confirm_offset_ + 1 : 0},
       {QStringLiteral("to"), confirm_offset_ + confirm_returned_}, {QStringLiteral("total"), confirm_matched_}}) : QString();
}

QString PackController::confirmDetailsText() const {
  if (!confirm_details_error_.isEmpty()) return confirm_details_error_;
  QStringList lines;
  if (confirm_kind_ == ConfirmDistribution) {
    if (i18n_) lines << i18n_->text(QStringLiteral("pack.page.source"), {{QStringLiteral("path"), confirm_source_}});
    for (const QVariant& raw : confirm_targets_) {
      const auto target = raw.toMap();
      lines << (i18n_ ? i18n_->text(QStringLiteral("pack.page.target_summary"),
          {{QStringLiteral("name"), text_of(target, "name")}, {QStringLiteral("path"), text_of(target, "path")},
           {QStringLiteral("expected"), int_of(target, "expected")}, {QStringLiteral("missing"), int_of(target, "missing")},
           {QStringLiteral("overwrites"), int_of(target, "overwrites")}, {QStringLiteral("unchanged"), int_of(target, "unchanged")},
           {QStringLiteral("extras"), int_of(target, "extras")}}) : QString());
    }
  }
  for (const QVariant& raw : confirm_items_) {
    const auto item = raw.toMap();
    if (confirm_kind_ == ConfirmDistribution) {
      const QString kind = text_of(item, "kind");
      lines << QStringLiteral("[%1 / %2] %3").arg(text_of(item, "target"), i18n_ ? i18n_->text(QStringLiteral("pack.page.kind.") + kind) : kind, text_of(item, "filename"));
      const QString source = text_of(item, "source_path"), path = text_of(item, "path");
      if (!source.isEmpty()) lines << source + QStringLiteral(" → ") + path;
      else if (!path.isEmpty()) lines << path;
      if (!text_of(item, "reason").isEmpty()) lines << text_of(item, "reason");
    } else if (confirm_kind_ == ConfirmExternal) {
      lines << text_of(item, "trigger_id");
      lines << text_of(item, "path");
    }
  }
  return lines.join(QLatin1Char('\n'));
}

QString PackController::auditStatus() const {
  if ((busy_ && job_operation_ == QLatin1String("check_products")) || audit_state_ == QLatin1String("checking"))
    return QStringLiteral("running");
  if (text_of(error_params_, "reason") == QLatin1String("preview_stale")) return QStringLiteral("stale");
  if (audit_state_ == QLatin1String("failed")) return QStringLiteral("failed");
  if (audit_state_ != QLatin1String("ready")) return QStringLiteral("unverified");
  return audit_aligned_ ? QStringLiteral("passed") : QStringLiteral("issues");
}

void PackController::runAudit() {
  if (!has_project_ || busy_) return;
  if (airProject()) initial_inspection_ = false;
  request(QStringLiteral("pack.audit"), {}, nullptr);
}

void PackController::syncPreview() {
  if (!has_project_ || busy_) return;
  pending_ = PendingSyncPreview;
  request(QStringLiteral("pack.sync.preview"), {},
          [this](bool ok, const QVariantMap&, const QString&, const QVariantMap&) {
            // 预览没起来（服务未就绪/被拒）→ 不留下等待态，否则下一次快照会
            // 把别人的状态当成本次预览结果弹出确认框。
            if (!ok) pending_ = PendingNone;
          });
}

void PackController::distributionPreview() {
  if (!canPreviewDistribution()) return;
  pending_ = PendingDistributionPreview;
  request(QStringLiteral("pack.distribution.preview"), {},
          [this](bool ok, const QVariantMap&, const QString&, const QVariantMap&) {
            if (!ok) pending_ = PendingNone;
          });
}

void PackController::armPreviewForTest(bool distribution) {
  pending_ = distribution ? PendingDistributionPreview : PendingSyncPreview;
}

void PackController::saveGroupGain(const QString& group, double gain) {
  if (!has_project_ || busy_ || saving_gain_ || !group_gains_.contains(group)) return;
  const double previous = group_gains_.value(group).toDouble();
  if (previous == gain) return;
  saving_gain_ = true;
  emit stateChanged();
  request(QStringLiteral("pack.gain.save"),
          {{QStringLiteral("project_path"), session_path_}, {QStringLiteral("group"), group},
           {QStringLiteral("gain"), gain}, {QStringLiteral("expected_gain"), previous}},
          [this](bool ok, const QVariantMap& result, const QString&, const QVariantMap&) {
            saving_gain_ = false;
            if (ok) group_gains_ = map_of(result, "group_gains_db");
          });
}

void PackController::buildOrCancel(const QString& rwrBeepMode) {
  if (!has_project_) return;
  if (building_) {
    request(QStringLiteral("pack.build.cancel"), {}, nullptr);
    return;
  }
  if (busy_ || !canBuild()) return;
  request(QStringLiteral("pack.build.start"),
          {{QStringLiteral("rwr_beep_mode"), rwrBeepMode.isEmpty() ? QStringLiteral("stock") : rwrBeepMode},
           {QStringLiteral("land_replace_prompt"), true}}, nullptr);
}

void PackController::debugOpen() {
  if (!has_project_ || busy_ || !canDebug()) return;
  request(QStringLiteral("pack.debug.open"), {}, nullptr);
}

void PackController::chooseProject(const QUrl& file) {
  const QString path = file.isLocalFile() ? file.toLocalFile() : file.toString();
  if (path.isEmpty() || busy_) return;
  const QVariantMap association = map_of(fmod_, "association");
  request(QStringLiteral("pack.association.save"),
          {{QStringLiteral("fmod_project"), path},
           {QStringLiteral("platform"), text_of(fmod_, "platform")},
           {QStringLiteral("expected_revision"), int_of(association, "revision")}},
          [this](bool ok, const QVariantMap& payload, const QString&, const QVariantMap&) {
            if (!ok) return;
            pending_ = PendingNone;
            // 关联变更后服务自动续跑检查；这里不把 rep 当快照用，直接重取状态。
            Q_UNUSED(payload);
            refresh();
          });
}

void PackController::selectPlatformAt(int index) {
  if (!has_project_ || busy_) return;
  const QString project = text_of(fmod_, "project_path");
  if (project.isEmpty()) return;
  const QStringList options = platformOptions();
  if (index < 0 || index >= options.size()) return;
  const QString platform = index == 0 ? QString() : options.at(index);
  const QVariantMap association = map_of(fmod_, "association");
  request(QStringLiteral("pack.association.save"),
          {{QStringLiteral("fmod_project"), project},
           {QStringLiteral("platform"), platform},
           {QStringLiteral("expected_revision"), int_of(association, "revision")}},
          [this](bool ok, const QVariantMap&, const QString&, const QVariantMap&) {
            if (ok) refresh();
          });
}

void PackController::acceptConfirm() {
  if (!confirmCanAccept()) return;
  if (confirmIsLandMissing()) {
    chooseLandMissing(QStringLiteral("silence"));
    return;
  }
  const ConfirmKind kind = confirm_kind_;
  const QString signature = confirm_signature_;
  confirm_kind_ = ConfirmNone;
  confirm_summary_.clear();
  emit confirmChanged();
  if (kind == ConfirmSync) {
    request(QStringLiteral("pack.sync.apply"),
            {{QStringLiteral("expected_mapping_signature"), signature}},
            nullptr);
  } else if (kind == ConfirmDistribution) {
    request(QStringLiteral("pack.distribution.apply"),
            {{QStringLiteral("expected_input_signature"), signature}}, nullptr);
  } else if (kind == ConfirmExternal) {
    request(QStringLiteral("pack.external.apply"),
            {{QStringLiteral("expected_signature"), signature}, {QStringLiteral("confirmed"), true}}, nullptr);
  }
}

void PackController::cancelConfirm() {
  if (confirm_kind_ == ConfirmNone) return;
  if (confirmIsLandMissing()) {
    chooseLandMissing(QStringLiteral("cancel"));
    return;
  }
  confirm_kind_ = ConfirmNone;
  confirm_summary_.clear();
  ++confirm_request_generation_;
  confirm_details_busy_ = false;
  emit confirmChanged();
}

void PackController::acceptLandMissingEmpty() {
  chooseLandMissing(QStringLiteral("empty"));
}

void PackController::chooseLandMissing(const QString& choice) {
  if (!confirmIsLandMissing()) return;
  confirm_kind_ = ConfirmNone;
  emit confirmChanged();
  request(QStringLiteral("pack.fmod.confirm_missing"),
          {{QStringLiteral("job_id"), land_missing_job_id_}, {QStringLiteral("choice"), choice}}, nullptr);
}

void PackController::clearError() {
  if (error_code_.isEmpty() && error_detail_.isEmpty()) return;
  error_code_.clear();
  error_params_.clear();
  error_detail_.clear();
  emit stateChanged();
}

void PackController::setError(const QString& code, const QVariantMap& params,
                              const QString& detail) {
  error_code_ = code;
  error_params_ = params;
  error_detail_ = detail;
  emit stateChanged();
}

// ---------------------------------------------------------------- 文案

QString PackController::rendered(const QString& code) const {
  if (code.isEmpty()) return {};
  if (!i18n_) return code;
  if (code == QLatin1String("pack_not_ready")) {
    const QString reason = error_params_.value(QStringLiteral("reason")).toString();
    const QString key = QStringLiteral("pack.blocker.") + reason;
    const QString label = i18n_->text(key);
    if (label != key) return label;
  }
  return i18n_->message(code, error_params_);
}

QString PackController::errorLabel() const { return rendered(error_code_); }

QString PackController::stepsText() const {
  if (!has_project_ || !i18n_) return {};
  return i18n_->text(QStringLiteral("pack.status"),
                     {{QStringLiteral("audit"),
                       i18n_->text(audit_aligned_ ? QStringLiteral("pack.status.aligned")
                                                  : QStringLiteral("pack.status.pending"))}});
}

QString PackController::auditTitleText() const {
  return i18n_ ? i18n_->text(QStringLiteral("pack.audit.title")) : QString();
}

QString PackController::distributionTitleText() const {
  return i18n_ ? i18n_->text(QStringLiteral("pack.dist.title")) : QString();
}

QString PackController::fmodTitleText() const {
  return i18n_ ? i18n_->text(QStringLiteral("pack.fmod.title")) : QString();
}

QString PackController::platformLabelText() const {
  return i18n_ ? i18n_->text(QStringLiteral("pack.fmod.platform")) : QString();
}

QString PackController::syncButtonText() const {
  return i18n_ ? i18n_->text(QStringLiteral("pack.sync")) : QString();
}

QString PackController::logEmptyText() const {
  return i18n_ ? i18n_->text(QStringLiteral("pack.log.empty")) : QString();
}

QString PackController::auditStateText() const {
  if (!has_project_ || !i18n_) return {};
  if (audit_state_ == QLatin1String("failed")) return auditLeadText();
  if (audit_state_ == QLatin1String("checking")) {
    return i18n_->text(QStringLiteral("pack.audit.busy"));
  }
  if (audit_state_.isEmpty() || audit_state_ == QLatin1String("idle")) {
    return i18n_->text(QStringLiteral("pack.audit.idle"));
  }
  return i18n_->text(QStringLiteral("pack.audit.summary"),
                     {{QStringLiteral("ready"), audit_ready_},
                      {QStringLiteral("total"), audit_total_}});
}

QString PackController::auditSummaryText() const {
  if (!has_project_ || !i18n_) return {};
  return i18n_->text(QStringLiteral("pack.audit.summary"),
                     {{QStringLiteral("ready"), audit_ready_},
                      {QStringLiteral("total"), audit_total_}});
}

QString PackController::auditNoteText() const {
  if (!has_project_ || !i18n_) return {};
  if (audit_state_ == QLatin1String("failed")) {
    return i18n_->text(QStringLiteral("pack.audit.failed"),
                       {{QStringLiteral("detail"), audit_error_}});
  }
  if (audit_aligned_) {
    return i18n_->text(QStringLiteral("pack.audit.aligned")) + QLatin1Char('\n')
           + i18n_->text(QStringLiteral("pack.audit.note"));
  }
  return i18n_->text(QStringLiteral("pack.audit.note"));
}

QString PackController::auditButtonText() const {
  return i18n_ ? i18n_->text(QStringLiteral("pack.audit.button")) : QString();
}

QString PackController::auditIssueText() const {
  if (!i18n_ || audit_issue_count_ <= 0) return {};
  if (audit_issue_count_ > issues_.count()) {
    // 服务只投影前 40 条：说清楚「显示前 N 条」，避免读成「就这么多问题」。
    return i18n_->text(QStringLiteral("pack.audit.issues_more"),
                       {{QStringLiteral("count"), audit_issue_count_},
                        {QStringLiteral("shown"), issues_.count()}});
  }
  return i18n_->text(QStringLiteral("pack.audit.issues"),
                     {{QStringLiteral("count"), audit_issue_count_}});
}

int PackController::issueListHeight() const {
  const int rows = issues_.count() > 6 ? 6 : issues_.count();
  return rows * 22;
}

QString PackController::distributionStateText() const {
  if (!i18n_ || !airProject()) return {};
  if (!distribution_applicable_) return i18n_->text(QStringLiteral("pack.page.no_distribution_rules"));
  if (!distribution_ready_) return i18n_->text(QStringLiteral("pack.dist.idle"));
  QString text = i18n_->text(QStringLiteral("pack.dist.counts"),
                             {{QStringLiteral("ready"), distribution_ready_count_},
                              {QStringLiteral("missing"), distribution_missing_count_},
                              {QStringLiteral("invalid"), distribution_invalid_count_}});
  if (distribution_satisfied_) {
    text += QLatin1Char('\n') + i18n_->text(QStringLiteral("pack.dist.satisfied"));
  }
  return text;
}

QString PackController::distributionButtonText() const {
  return i18n_ ? i18n_->text(QStringLiteral("pack.dist.button")) : QString();
}

QString PackController::executableText() const {
  if (!i18n_) return {};
  const QString path = text_of(fmod_, "executable");
  if (path.isEmpty()) return i18n_->text(QStringLiteral("pack.fmod.executable_none"));
  return i18n_->text(QStringLiteral("pack.fmod.executable"), {{QStringLiteral("path"), path}});
}

QString PackController::versionText() const {
  const QString version = text_of(fmod_, "version");
  if (!i18n_ || version.isEmpty()) return {};
  return i18n_->text(QStringLiteral("pack.fmod.version"),
                     {{QStringLiteral("version"), version}});
}

QString PackController::projectText() const {
  if (!i18n_) return {};
  const QString path = text_of(fmod_, "project_path");
  if (path.isEmpty()) return i18n_->text(QStringLiteral("pack.fmod.project_none"));
  return i18n_->text(QStringLiteral("pack.fmod.project"), {{QStringLiteral("path"), path}});
}

QString PackController::assetsText() const {
  if (!i18n_) return {};
  const int required = int_of(mapping_, "required_count");
  if (required <= 0) return {};
  return i18n_->text(QStringLiteral("pack.fmod.assets"),
                     {{QStringLiteral("required"), required},
                      {QStringLiteral("matched"), int_of(mapping_, "matched_count")},
                      {QStringLiteral("missing"), int_of(mapping_, "missing_count")},
                      {QStringLiteral("mismatch"), int_of(mapping_, "mismatch_count")}});
}

QVariantList PackController::landAssetWarningPaths() const {
  return mapping_.value(QStringLiteral("asset_warning_paths")).toList();
}

QString PackController::landAssetWarningText() const {
  const auto count = landAssetWarningPaths().size();
  if (!i18n_ || count == 0) return {};
  return i18n_->text(QStringLiteral("pack.land.asset_warning"), {{QStringLiteral("count"), count}});
}

QString PackController::landAssetBuildText() const {
  if (!i18n_ || land_asset_build_.isEmpty()) return {};
  if (land_asset_build_.contains(QStringLiteral("silence_count"))) {
    return i18n_->text(QStringLiteral("pack.land.rebuild_result"),
                      {{QStringLiteral("matched"), int_of(land_asset_build_, "matched_count")},
                       {QStringLiteral("copied"), int_of(land_asset_build_, "copied_count")},
                       {QStringLiteral("cleaned"), int_of(land_asset_build_, "cleaned_count")},
                       {QStringLiteral("missing"), int_of(land_asset_build_, "missing_count")},
                       {QStringLiteral("unmapped"), int_of(land_asset_build_, "unmapped_copy_count")},
                       {QStringLiteral("silence"), int_of(land_asset_build_, "silence_count")},
                       {QStringLiteral("empty"), int_of(land_asset_build_, "empty_count")}});
  }
  if (land_asset_build_.contains(QStringLiteral("matched_count"))) {
    return i18n_->text(QStringLiteral("pack.land.in_place_result"),
                      {{QStringLiteral("matched"), int_of(land_asset_build_, "matched_count")},
                       {QStringLiteral("copied"), int_of(land_asset_build_, "copied_count")},
                       {QStringLiteral("overwritten"), int_of(land_asset_build_, "overwritten_count")},
                       {QStringLiteral("cleaned"), int_of(land_asset_build_, "cleaned_count")},
                       {QStringLiteral("missing"), int_of(land_asset_build_, "missing_count")},
                       {QStringLiteral("unverified"), int_of(land_asset_build_, "unverified_count")}});
  }
  return i18n_->text(QStringLiteral("pack.land.asset_build"),
                    {{QStringLiteral("copied"), int_of(land_asset_build_, "copied_count")},
                     {QStringLiteral("existing"), int_of(land_asset_build_, "existing_count")},
                     {QStringLiteral("referenced"), int_of(land_asset_build_, "referenced_count")},
                     {QStringLiteral("unconfirmed"), int_of(land_asset_build_, "unconfirmed_count")}});
}

QString PackController::fmodMessageText() const {
  if (!i18n_) return {};
  QStringList messages;
  for (const char* key : {"executable_error", "project_error", "build_error", "message"}) {
    const QString value = text_of(fmod_, key);
    if (!value.isEmpty() && !messages.contains(value)) messages << value;
  }
  if (text_of(fmod_, "selection_source") == QLatin1String("global")) {
    messages.prepend(i18n_->text(QStringLiteral("pack.fmod.global")));
  }
  if (distribution_applicable_ && !text_of(map_of(fmod_, "association"), "project_path").isEmpty()) {
    const QString reason = !audit_aligned_ ? (audit_signature_.isEmpty() ? QStringLiteral("audit_missing")
         : QStringLiteral("audit_not_aligned")) : !distribution_satisfied_ ? QStringLiteral("distribution_required") : QString();
    if (!reason.isEmpty()) messages.prepend(i18n_->text(QStringLiteral("pack.fmod.association_waiting"),
        {{QStringLiteral("reason"), i18n_->text(QStringLiteral("pack.blocker.") + reason)}}));
  }
  return messages.join(QLatin1Char('\n'));
}

QString PackController::debugHintText() const {
  return i18n_ ? i18n_->text(QStringLiteral("pack.fmod.debug_hint")) : QString();
}

QString PackController::buildHintText() const {
  if (!i18n_) return {};
  return i18n_->text(category_ == QLatin1String("land") ? QStringLiteral("pack.land.build_hint")
                                                       : QStringLiteral("pack.build.hint"));
}

QStringList PackController::platformOptions() const {
  QStringList options;
  if (i18n_) options << i18n_->text(QStringLiteral("pack.fmod.platform_all"));
  const QVariantList platforms = fmod_.value(QStringLiteral("platforms")).toList();
  for (const QVariant& platform : platforms) options << platform.toString();
  return options;
}

int PackController::platformIndex() const {
  const QString current = text_of(fmod_, "platform");
  if (current.isEmpty()) return 0;
  const QStringList options = platformOptions();
  const int index = options.indexOf(current);
  return index < 0 ? 0 : index;
}

QString PackController::buildButtonText() const {
  if (!i18n_) return {};
  return i18n_->text(building_ ? QStringLiteral("pack.build.cancel")
                               : QStringLiteral("pack.build"));
}

QString PackController::chooseButtonText() const {
  return i18n_ ? i18n_->text(QStringLiteral("pack.fmod.choose")) : QString();
}

QString PackController::fsproFilter() const {
  return i18n_ ? i18n_->text(QStringLiteral("pack.fmod.filter_fspro")) : QString();
}

QString PackController::debugButtonText() const {
  return i18n_ ? i18n_->text(QStringLiteral("pack.fmod.debug")) : QString();
}

QString PackController::logTitleText() const {
  return i18n_ ? i18n_->text(QStringLiteral("pack.log.title")) : QString();
}

QString PackController::emptyHintText() const {
  if (!i18n_ || has_project_) return {};
  return i18n_->text(QStringLiteral("pack.hint"));
}

// 校对打包页读数条 / 字段行
namespace {

QVariantMap pack_cell(const QString& label, const QString& value) {
  QVariantMap cell;
  cell.insert(QStringLiteral("label"), label);
  cell.insert(QStringLiteral("value"), value);
  return cell;
}

QString pack_number(int value) { return QString::number(value); }

// 未核对时的占位不是 0——0 会被读成「零个问题」
QString pack_unknown() { return QString(QChar(0x2014)); }

}  // namespace

// 没有签名但有对齐结论或问题数，按「已知」处理，避免把真实数字显示成「—」
bool PackController::auditKnown() const {
  return !audit_signature_.isEmpty() || audit_aligned_ || audit_issue_count_ > 0;
}

QVariantList PackController::auditStats() const {
  if (!has_project_ || !i18n_) return {};
  const bool known = auditKnown();
  const QString expected = known ? pack_number(audit_total_) : pack_unknown();
  const QString ready = known ? pack_number(audit_ready_) : pack_unknown();
  const QString issues = known ? pack_number(audit_issue_count_) : pack_unknown();
  return {
      pack_cell(i18n_->text(QStringLiteral("pack.stat.expected")), expected),
      pack_cell(i18n_->text(QStringLiteral("pack.stat.ready")), ready),
      pack_cell(i18n_->text(QStringLiteral("pack.stat.issues")), issues),
  };
}

QVariantList PackController::distributionStats() const {
  if (!has_project_ || !i18n_ || !distribution_applicable_) return {};
  const bool known = distribution_ready_;
  return {
      pack_cell(i18n_->text(QStringLiteral("pack.stat.slots_ready")),
                known ? pack_number(distribution_ready_count_) : pack_unknown()),
      pack_cell(i18n_->text(QStringLiteral("pack.stat.missing")),
                known ? pack_number(distribution_missing_count_) : pack_unknown()),
      pack_cell(i18n_->text(QStringLiteral("pack.stat.invalid")),
                known ? pack_number(distribution_invalid_count_) : pack_unknown()),
  };
}

QString PackController::distributionNoteText() const {
  if (!i18n_ || !airProject()) return {};
  if (!distribution_applicable_) return i18n_->text(QStringLiteral("pack.page.no_distribution_rules"));
  if (!distribution_ready_) return i18n_->text(QStringLiteral("pack.dist.idle"));
  if (distribution_satisfied_) return i18n_->text(QStringLiteral("pack.dist.satisfied"));
  return {};
}

QVariantList PackController::assetsStats() const {
  if (!i18n_) return {};
  // 读数条按预览稿常驻：没有关联工程 / 映射时三格显示「—」，不把整条藏掉（否则卡片结构随数据变形）
  const int required = int_of(mapping_, "required_count");
  const bool known = required > 0;
  return {
      pack_cell(i18n_->text(QStringLiteral("pack.stat.assets")),
                known ? pack_number(required) : pack_unknown()),
      pack_cell(i18n_->text(QStringLiteral("pack.stat.matched")),
                known ? pack_number(int_of(mapping_, "matched_count")) : pack_unknown()),
      pack_cell(i18n_->text(QStringLiteral("pack.stat.replace")),
                known ? pack_number(int_of(mapping_, "mismatch_count")) : pack_unknown()),
  };
}

// < 0 = 还没核对过（QML 据此不画进度条）；0..1 = 已就绪占比
double PackController::auditProgress() const {
  if (!has_project_ || audit_total_ <= 0 || !auditKnown()) return -1.0;
  return static_cast<double>(audit_ready_) / static_cast<double>(audit_total_);
}

QString PackController::auditBadgeText() const {
  if (!has_project_ || !i18n_) return {};
  if (audit_state_ == QLatin1String("checking")) {
    return i18n_->text(QStringLiteral("pack.audit.busy"));
  }
  if (audit_aligned_) return i18n_->text(QStringLiteral("pack.status.aligned"));
  if (!auditKnown()) return i18n_->text(QStringLiteral("pack.audit.idle"));
  return i18n_->text(QStringLiteral("pack.status.pending"));
}

QString PackController::auditLeadText() const {
  if (!has_project_ || !i18n_) return {};
  if (audit_state_ == QLatin1String("failed")) {
    return i18n_->text(QStringLiteral("pack.audit.failed"),
                       {{QStringLiteral("detail"), audit_error_}});
  }
  if (audit_aligned_) return i18n_->text(QStringLiteral("pack.audit.aligned"));
  return {};
}

QString PackController::auditBoundaryText() const {
  const auto note = i18n_ ? i18n_->text(QStringLiteral("pack.audit.note")) : QString();
  if (client_ && client_->patchProject() && !update_output_.isEmpty()
      && update_output_ == QDir::cleanPath(publishedOutputPath())) {
    return tr("本次另存含 %1 条静音占位。").arg(update_silence_count_) + note;
  }
  return note;
}

QString PackController::fmodExecutableValue() const {
  if (!i18n_) return {};
  const QString path = text_of(fmod_, "executable");
  return path.isEmpty() ? i18n_->text(QStringLiteral("pack.fmod.executable_none")) : path;
}

QString PackController::fmodVersionValue() const { return text_of(fmod_, "version"); }

QString PackController::fmodProjectValue() const {
  if (!i18n_) return {};
  const QString path = text_of(fmod_, "project_path");
  return path.isEmpty() ? i18n_->text(QStringLiteral("pack.fmod.project_none")) : path;
}

QString PackController::buildTargetValue() const {
  if (!i18n_ || !distribution_applicable_) return {};
  return i18n_->text(QStringLiteral("pack.build.target_value"));
}

QString PackController::jobText() const {
  if (!i18n_ || !busy_) return {};
  if (building_) {
    const QString phase = text_of(job_, "stage");
    QString key = QStringLiteral("pack.build.phase.audit");
    if (phase == QLatin1String("sync")) key = QStringLiteral("pack.build.phase.sync");
    else if (phase == QLatin1String("rwr")) key = QStringLiteral("pack.build.phase.rwr");
    else if (phase == QLatin1String("compile")) key = QStringLiteral("pack.build.phase.compile");
    else if (phase == QLatin1String("verify")) key = QStringLiteral("pack.build.phase.verify");
    const QString label = i18n_->text(key);
    return job_total_ > 0
        ? i18n_->text(QStringLiteral("pack.build.phase.count"),
                      {{QStringLiteral("phase"), label}, {QStringLiteral("done"), job_done_},
                       {QStringLiteral("total"), job_total_}})
        : label;
  }
  return i18n_->text(QStringLiteral("pack.job.running"));
}

bool PackController::canAudit() const { return has_project_ && !busy_; }

bool PackController::canSync() const {
  return has_project_ && !busy_ && bool_of(mapping_, "can_synchronize")
         && (distribution_applicable_ ? audit_aligned_ && distribution_satisfied_ : !bool_of(mapping_, "verified"));
}

bool PackController::rwrNoLoopAvailable() const {
  return mapping_.value(QStringLiteral("rwr_modes")).toStringList().contains(QStringLiteral("no_loop"));
}

QString PackController::rwrNoLoopReason() const {
  const auto reason = mapping_.value(QStringLiteral("rwr_no_loop_error")).toString();
  return reason.isEmpty() ? i18n_->text(QStringLiteral("pack.redesign.rwr_no_loop_unavailable")) : reason;
}

QString PackController::publishedOutputPath() const {
  if (!all_output_path_.isEmpty()) return QFileInfo(all_output_path_).absolutePath();
  return published_root_;
}

bool PackController::canDebug() const {
  const QString associated = text_of(map_of(fmod_, "association"), "project_path");
  const QString inspected = text_of(fmod_, "project_path");
  return has_project_ && !busy_ && bool_of(fmod_, "can_debug") && !associated.isEmpty()
         && QDir::cleanPath(associated) == QDir::cleanPath(inspected);
}

QString PackController::blockerText() const {
  if (!i18n_ || busy_ || blockers_.isEmpty()) return {};
  QStringList labels;
  for (const QString& blocker : blockers_) {
    if (blocker == QLatin1String("fmod_invalid") && !text_of(fmod_, "project_error").isEmpty()) {
      labels << text_of(fmod_, "project_error");
      continue;
    }
    // A valid .fspro and missing/invalid FMOD executable are distinct blockers.
    // Keep the service's readiness code; use the verified inspection detail.
    if (blocker == QLatin1String("fmod_invalid") && !text_of(fmod_, "project_path").isEmpty()
        && text_of(fmod_, "project_error").isEmpty()
        && !text_of(fmod_, "executable_error").isEmpty()) {
      const QString executable = text_of(fmod_, "executable");
      labels << (executable.isEmpty() ? i18n_->text(QStringLiteral("pack.fmod.executable_none"))
                                     : text_of(fmod_, "executable_error"));
      continue;
    }
    if (blocker == QLatin1String("fmod_invalid") && !text_of(fmod_, "build_error").isEmpty()) {
      labels << text_of(fmod_, "build_error");
      continue;
    }
    const QString key = QStringLiteral("pack.blocker.") + blocker;
    const QString label = i18n_->text(key);
    labels << (label == key ? blocker : label);
  }
  return labels.join(QStringLiteral(" · "));
}

QString PackController::logText() const { return log_lines_.join(QLatin1Char('\n')); }

QString PackController::confirmTitle() const {
  if (!i18n_) return {};
  if (confirm_kind_ == ConfirmSync) return i18n_->text(QStringLiteral("pack.confirm.sync.title"));
  if (confirm_kind_ == ConfirmDistribution) {
    return i18n_->text(QStringLiteral("pack.confirm.dist.title"));
  }
  if (confirm_kind_ == ConfirmExternal) return i18n_->text(QStringLiteral("pack.page.external_title"));
  if (confirmIsLandMissing()) return i18n_->text(QStringLiteral("pack.land.missing_title"));
  return {};
}

QString PackController::confirmText() const {
  if (!i18n_) return {};
  if (confirm_kind_ == ConfirmSync) return i18n_->text(QStringLiteral("pack.confirm.sync.text"));
  if (confirm_kind_ == ConfirmDistribution) {
    return i18n_->text(QStringLiteral("pack.confirm.dist.text"));
  }
  if (confirm_kind_ == ConfirmExternal) return i18n_->text(QStringLiteral("pack.page.external_confirm"));
  if (confirmIsLandMissing()) {
    return i18n_->text(QStringLiteral("pack.land.missing_question"),
                      {{QStringLiteral("count"), land_missing_count_}});
  }
  return {};
}

QString PackController::confirmSummary() const {
  if (confirmIsLandMissing() && i18n_) return i18n_->text(QStringLiteral("pack.land.missing_warning"));
  return confirm_summary_;
}

QString PackController::confirmAcceptText() const {
  if (!i18n_) return {};
  return i18n_->text(confirmIsLandMissing() ? QStringLiteral("pack.land.missing_silence")
                                            : QStringLiteral("pack.confirm.accept"));
}

QString PackController::confirmCancelText() const {
  return i18n_ ? i18n_->text(QStringLiteral("pack.confirm.cancel")) : QString();
}

QString PackController::confirmEmptyText() const {
  return i18n_ ? i18n_->text(QStringLiteral("pack.land.missing_empty")) : QString();
}

}  // namespace vocalis::app
